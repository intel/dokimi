# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Code Mode: one ``run_code`` tool whose Python code calls the arm's own tools.

The model sees a single tool. Its code runs in a fresh ``python -I`` child with an
empty environment and a temporary working directory. Each call the code makes to
an inner tool is a loopback HTTP request (random token) that the host answers by
calling the inner :class:`Tool` in-process; the call is kept in the transcript
with ``via: "code"``. Only what the code prints goes back to the model.

Linux Landlock restricts ordinary filesystem writes and filesystem entry changes
to the temporary working directory. The child retains filesystem reads and
networking, so Code Mode is intended for externally isolated environments.
"""

from __future__ import annotations

import builtins
import hmac
import json
import keyword
import logging
import re
import secrets
import socket
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Sequence, Tuple

from dokimi import process
from dokimi.files import InputError

from .base import Tool, argument_problem

logger = logging.getLogger(__name__)

#: Name of the one tool the model sees in a code arm.
RUN_CODE = "run_code"
#: Characters of a tool result matched against the printed output to tell
#: whether the model saw it (``reached_model``).
REACHED_PROBE_CHARS = 60
_TAIL_CHARS = 1000
_MAX_REQUEST_BYTES = 1 << 20
_MAX_HANDLERS = 8
_REQUEST_READ_TIMEOUT_SEC = 5.0

_LANDLOCK = r'''
import ctypes, os, sys

def restrict_filesystem_writes():
    if sys.platform != "linux" or os.uname().machine not in ("x86_64", "aarch64"):
        raise RuntimeError("run_code requires Linux x86-64 or ARM64 with Landlock ABI 3 or newer")

    # Linux landlock.h and the x86-64/ARM64 unistd syscall tables.
    create_ruleset, add_rule, restrict_self = 444, 445, 446
    create_ruleset_version, rule_path_beneath, set_no_new_privs = 1, 1, 38
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.argtypes = [ctypes.c_long]
    libc.syscall.restype = ctypes.c_long

    def checked(result):
        if result < 0:
            errno = ctypes.get_errno()
            raise OSError(errno, os.strerror(errno))
        return result

    if libc.syscall(create_ruleset, None, ctypes.c_size_t(0), create_ruleset_version) < 3:
        raise RuntimeError("run_code requires an enabled Landlock ABI 3 or newer")

    # WRITE_FILE plus REMOVE_*, MAKE_*, REFER and TRUNCATE, through ABI 3.
    handled = ctypes.c_uint64((1 << 1) | (((1 << 15) - 1) ^ ((1 << 4) - 1)))

    class PathBeneath(ctypes.Structure):
        _layout_ = "ms"
        _pack_ = 1
        _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]

    fd = checked(libc.syscall(create_ruleset, ctypes.byref(handled), ctypes.sizeof(handled), 0))
    try:
        directory = os.open(".", os.O_PATH | os.O_CLOEXEC)
        try:
            rule = PathBeneath(handled.value, directory)
            checked(libc.syscall(add_rule, fd, rule_path_beneath, ctypes.byref(rule), 0))
        finally:
            os.close(directory)
        checked(libc.prctl(set_no_new_privs, 1, 0, 0, 0))
        checked(libc.syscall(restrict_self, fd, 0))
    finally:
        os.close(fd)
'''

_CHILD = _LANDLOCK + r'''
import io, json, threading, traceback, urllib.request
url, token, report_path, output_path = sys.argv[1:]
payload = json.loads(sys.stdin.read())
sys.stdin = io.StringIO("")
report = open(report_path, "w", encoding="ascii")
output = open(output_path, "wb", buffering=0)

class Output(io.TextIOBase):
    chars = 0
    lock = threading.Lock()

    def write(self, text):
        if not isinstance(text, str):
            raise TypeError("write() argument must be str")
        with self.lock:
            remaining = max(0, payload["max_output"] - self.chars)
            if remaining and text:
                output.write(text[:remaining].encode("utf-8", errors="surrogatepass"))
            self.chars += len(text)
        return len(text)

buf = Output()
sys.stdout = buf
sys.stderr = buf

def call_tool(name, **kwargs):
    body = json.dumps({"tool": name, "args": kwargs}).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json", "X-Run-Token": token})
    with urllib.request.urlopen(req, timeout=60) as resp:
        reply = json.loads(resp.read())
    if "error" in reply:
        raise RuntimeError(reply["error"])
    return reply["result"]


scope = {"__name__": "__run_code__", "call_tool": call_tool}
for _name in payload["functions"]:
    scope[_name] = (lambda n: lambda **kwargs: call_tool(n, **kwargs))(_name)
error = None
try:
    restrict_filesystem_writes()
    exec(compile(payload["code"], "<run_code>", "exec"), scope)
except BaseException:
    error = traceback.format_exc()
with buf.lock:
    with report:
        json.dump({"stdout_chars": buf.chars, "error": error[-payload["max_error"]:] if error else None}, report)
    output.close()
'''


@dataclass(frozen=True)
class CodeLimits:
    """Budgets for one ``run_code`` call; the same values apply in every code arm."""

    timeout_sec: float = 20.0
    max_inner_calls: int = 50
    max_output_chars: int = 4000
    cpu_sec: int = 30
    memory_bytes: int = 1 << 30


def require_code_mode(limits: CodeLimits) -> None:
    """Check the same Landlock setup and process limits before constructing an arm."""
    with tempfile.TemporaryDirectory(prefix="run-code-check-") as work:
        try:
            probe = process.run(
                [sys.executable, "-I", "-c", _LANDLOCK + "\nrestrict_filesystem_writes()"],
                timeout=10, env=process.Env.only(), cwd=work,
                limits=process.Limits(cpu_sec=limits.cpu_sec, memory_bytes=limits.memory_bytes),
            )
        except (ValueError, OSError) as exc:
            raise InputError(f"Code Mode is unavailable: {exc}") from exc
    if not probe.ok:
        reason = probe.stderr.strip().splitlines()
        detail = reason[-1] if reason else "the Landlock preflight did not complete"
        raise InputError(f"Code Mode is unavailable: {detail}")


@dataclass
class SnippetRun:
    """What one snippet did: its status, the printed text it kept, and its inner calls."""

    status: str  # "ok" | "error" | "timeout"
    stdout: str
    stdout_chars: int
    error: Optional[str]
    #: ``(transcript record, full inner result)`` per recorded inner attempt.
    calls: List[Tuple[Dict[str, Any], str]]
    denied: int
    elapsed_sec: float
    failure_note: str = ""


class _Bridge:
    """Answers the child's inner-call requests for one run; calls are serialised."""

    def __init__(self, tools: Dict[str, Tool], max_calls: int):
        self.tools = tools
        self.max_calls = max_calls
        self.token = secrets.token_hex(16)
        self.attempts = 0
        self.denied = 0
        self._closed = threading.Event()
        self.calls: List[Tuple[Dict[str, Any], str]] = []
        self._lock = threading.Lock()

    def close(self) -> None:
        """Stop admitting calls immediately, even while the current call holds the lock."""
        self._closed.set()

    def snapshot(self) -> Tuple[List[Tuple[Dict[str, Any], str]], int]:
        """Wait for the active call and collect its record with the earlier calls."""
        with self._lock:
            return self.calls.copy(), self.denied

    def handle(self, tool_name: Any, args: Any) -> Dict[str, Any]:
        with self._lock:
            if self._closed.is_set():
                return {"error": "the run has finished"}
            if self.attempts >= self.max_calls:
                self.denied += 1
                return {"error": f"inner call budget of {self.max_calls} reached"}
            self.attempts += 1
            tool = self.tools.get(tool_name) if isinstance(tool_name, str) else None
            t0 = time.monotonic()
            if tool is None:
                name = tool_name if isinstance(tool_name, str) else None
                arguments = args if isinstance(args, dict) else {}
                result = f"unknown tool or bad arguments: {tool_name!r}"
                return self._record(name, arguments, result, t0, "unknown_tool")
            if not isinstance(args, dict):
                result = "invalid tool arguments: expected a JSON object"
                return self._record(tool.name, {}, result, t0, "malformed_args")
            problem = argument_problem(tool, args)
            if problem:
                return self._record(tool.name, args, f"invalid tool arguments: {problem}", t0, "malformed_args")
            return self._run(tool, args)

    def _run(self, tool: Tool, args: Dict[str, Any]) -> Dict[str, Any]:
        t0 = time.monotonic()
        error = None
        try:
            result = str(tool.call(**args))
        except Exception as exc:  # reported to the code, which decides what to do with it
            logger.exception("Code-mode tool %s raised", tool.name)
            error = "tool_error"
            result = f"{type(exc).__name__}: {exc}"
        return self._record(tool.name, args, result, t0, error)

    def _record(self, name: Optional[str], args: Dict[str, Any], result: str,
                t0: float, error: Optional[str]) -> Dict[str, Any]:
        record: Dict[str, Any] = {
            "tool": name, "arguments": args, "via": "code",
            "result_preview": result[:200], "result_chars": len(result),
            "tool_elapsed_sec": round(time.monotonic() - t0, 4),
        }
        if error:
            record["error"] = error
        self.calls.append((record, result))
        return {"error": result} if error else {"result": result}


def _handler_for(bridge: _Bridge):
    class Handler(BaseHTTPRequestHandler):
        timeout = _REQUEST_READ_TIMEOUT_SEC

        def do_POST(self) -> None:  # noqa: N802 - http.server's name
            if not hmac.compare_digest(self.headers.get("X-Run-Token", ""), bridge.token):
                self.send_error(403)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if size > _MAX_REQUEST_BYTES:
                    self.send_error(413)
                    return
                if size <= 0 or len(self.headers.get_all("Content-Length", [])) != 1:
                    self.send_error(400)
                    return
                request = json.loads(self.rfile.read(size))
                reply = bridge.handle(request.get("tool"), request.get("args", {}))
            except (ValueError, TypeError, AttributeError, RecursionError) as exc:
                reply = {"error": f"bad request: {exc}"}
            data = json.dumps(reply).encode("utf-8", errors="replace")
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except OSError:  # the child was killed while its call ran; nobody reads the reply
                return

        def log_message(self, format: str, *args: Any) -> None:
            return  # one line per inner call would flood the run log

    return Handler


class _BridgeServer(ThreadingHTTPServer):
    """Bound the number of sockets that can hold request bodies in memory."""

    def __init__(self, bridge: _Bridge):
        self._slots = threading.BoundedSemaphore(_MAX_HANDLERS)
        super().__init__(("127.0.0.1", 0), _handler_for(bridge))

    def process_request(self, request: socket.socket | tuple[bytes, socket.socket], client_address: tuple[str, int]) -> None:
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request: socket.socket | tuple[bytes, socket.socket], client_address: tuple[str, int]) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def _function_names(tools: Sequence[Tool]) -> List[str]:
    """Inner tool names that can be Python functions in the code's scope."""
    def usable(name: str) -> bool:
        return (name.isidentifier() and not keyword.iskeyword(name)
                and not hasattr(builtins, name) and name != "call_tool")
    return [t.name for t in tools if usable(t.name)]


def _parse_child(report: bytes) -> Optional[Dict[str, Any]]:
    try:
        parsed = json.loads(report)
    except (ValueError, RecursionError):
        return None
    if (isinstance(parsed, dict)
            and type(parsed.get("stdout_chars")) is int and parsed["stdout_chars"] >= 0
            and isinstance(parsed.get("error"), (str, type(None)))):
        return parsed
    return None


def run_snippet(code: str, tools: Sequence[Tool], limits: CodeLimits) -> SnippetRun:
    """Run ``code`` in a child process; inner tool calls go to ``tools`` in this process."""
    bridge = _Bridge({t.name: t for t in tools}, limits.max_inner_calls)
    server = _BridgeServer(bridge)
    serving = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                               daemon=True)
    serving.start()
    started = time.monotonic()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/call"
        payload = json.dumps({"code": code, "functions": _function_names(tools),
                              "max_output": limits.max_output_chars, "max_error": _TAIL_CHARS})
        with tempfile.TemporaryDirectory(prefix="run-code-") as work:
            with tempfile.NamedTemporaryFile(dir=work) as report, tempfile.NamedTemporaryFile(dir=work) as output:
                done = process.run(
                    [sys.executable, "-I", "-c", _CHILD, url, bridge.token, report.name, output.name],
                    timeout=limits.timeout_sec, env=process.Env.only(), cwd=work, input=payload,
                    limits=process.Limits(cpu_sec=limits.cpu_sec, memory_bytes=limits.memory_bytes),
                )
                parsed = _parse_child(report.read(12 * _TAIL_CHARS + 128))
                prefix = output.read(4 * max(limits.max_output_chars, 0))
                try:
                    stdout = prefix.decode("utf-8", errors="surrogatepass")
                except UnicodeDecodeError:
                    stdout = prefix.decode("utf-8", errors="replace")
                stdout = stdout[:max(limits.max_output_chars, 0)]
    finally:
        bridge.close()
        server.shutdown()
        server.server_close()
        serving.join()
    return _outcome(done, parsed, stdout, bridge, started)


def _outcome(done: process.Completed, parsed: Optional[Dict[str, Any]], stdout: str, bridge: _Bridge,
             started: float) -> SnippetRun:
    status, chars, error = "timeout", len(stdout), None
    failure_note = ""
    if not done.timed_out:
        if parsed is None:  # the child died before it reported (memory or CPU limit, crash)
            status = "error"
            failure_note = done.stderr[-_TAIL_CHARS:] or f"child exited with code {done.returncode}"
        else:
            status = "error" if parsed.get("error") else "ok"
            chars, error = max(chars, parsed["stdout_chars"]), parsed.get("error")
    calls, denied = bridge.snapshot()
    return SnippetRun(status, stdout, chars, error, calls, denied,
                      round(time.monotonic() - started, 4), failure_note)


def _model_text(run: SnippetRun, limits: CodeLimits) -> str:
    parts = [run.stdout.rstrip("\n")]
    if run.stdout_chars > len(run.stdout):
        parts.append(f"\n[output truncated: {run.stdout_chars} chars in total]")
    if run.status == "timeout":
        parts.append(f"\n[timed out after {limits.timeout_sec:g}s]")
    elif run.status == "error":
        parts.append(f"\n[error]\n{(run.error or run.failure_note)[-_TAIL_CHARS:]}")
    if run.denied:
        parts.append(f"\n[{run.denied} inner call(s) refused: budget of {limits.max_inner_calls} reached]")
    return "".join(parts).strip() or "(no output)"


def _describe(tools: Sequence[Tool], limits: CodeLimits) -> str:
    lines = [
        "Run Python code and get back what it prints. Only printed output comes back to you.",
        "Inside the code, these functions call the tools and return the result as a string:",
    ]
    for tool in tools:
        params = sorted((tool.parameters or {}).get("properties", {}))
        lines.append(f"- {tool.name}({', '.join(p + '=...' for p in params)}): {tool.description}")
        lines.append(f"  Argument schema: {json.dumps(tool.parameters, sort_keys=True)}")
    lines.append("call_tool(name, **kwargs) calls any of them by name.")
    lines.append(f"Limits: {limits.timeout_sec:g} s, {limits.max_inner_calls} tool calls, "
                 f"{limits.max_output_chars} characters of output.")
    return "\n".join(lines)


class RunCodeTool(Tool):
    """The one tool of a code arm: runs model code over ``tools``, keeps their calls for the transcript."""

    name = RUN_CODE
    parameters: Dict[str, Any] = {
        "type": "object",
        "properties": {"code": {"type": "string", "description": "Python source to run."}},
        "required": ["code"],
    }

    def __init__(self, tools: Sequence[Tool], limits: CodeLimits = CodeLimits()):
        self.inner = list(tools)
        self.limits = limits
        self.description = _describe(self.inner, limits)
        self._pending: Optional[Dict[str, Any]] = None

    def telemetry_tools(self) -> List[Tool]:
        return list(self.inner)

    def call(self, **kwargs: Any) -> str:
        run = run_snippet(str(kwargs.get("code", "")), self.inner, self.limits)
        shown = _model_text(run, self.limits)
        self._pending = _side_records(run, shown)
        return shown

    def drain(self) -> Optional[Dict[str, Any]]:
        pending, self._pending = self._pending, None
        return pending


def _reached(full: str, shown: str) -> bool:
    """True when the head of a result is in the model-visible text, as a token and as a printed repr.

    A result longer than the probe is matched on its head alone: the printed text may run
    on into a word after the cut. A result that fits the probe must also end at a word
    boundary, so ``1`` is not found inside ``10``.
    """
    text = full.strip()
    if not text:
        return False
    head = full[:REACHED_PROBE_CHARS]
    # Each probe's word-boundary tail follows its own length. A blank head is skipped for the repr
    # probe: it would match any run of spaces in the output.
    probes = [(text[:REACHED_PROBE_CHARS], len(text) <= REACHED_PROBE_CHARS)]
    if head.strip():
        # The appended quote selects the full string's repr style and is itself unescaped.
        quote = "'" if "'" in full and '"' not in full else '"'
        probes.append((repr(head + quote)[1:-2], len(full) <= REACHED_PROBE_CHARS))
    return any(
        re.search(r"(?<!\w)" + re.escape(probe) + (r"(?!\w)" if whole else ""), shown)
        for probe, whole in probes)


def _side_records(run: SnippetRun, shown: str) -> Dict[str, Any]:
    inner = []
    for record, full in run.calls:
        record["reached_model"] = (
            _reached(full, run.stdout) or _reached(full, (run.error or "")[-_TAIL_CHARS:])
        )
        inner.append(record)
    return {
        "run": {
            "status": run.status,
            "stdout_chars": run.stdout_chars,
            "result_chars_to_model": len(shown),
            "result_chars_internal": sum(len(full) for _, full in run.calls),
            "inner_calls": len(run.calls),
            "denied": run.denied,
            "elapsed_sec": run.elapsed_sec,
        },
        "inner": inner,
    }
