# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Code Mode: the run_code sandbox, its bridge to the arm's tools, and the code arm's grammar."""

from __future__ import annotations

import ctypes
import http.client
import json
import os
import socket
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

import dokimi.eval.agent_runner as ar_mod
import dokimi.treatments.code_mode as code_mode
from dokimi.eval.agent_runner import run_agent_loop
from dokimi.eval.arm_summary import summarize_agentic_usage
from dokimi.skills import load_skill
from dokimi.treatments import create_treatment
from dokimi.treatments.arms import CodeModeTreatment
from dokimi.treatments.base import Tool
from dokimi.treatments.code_mode import CodeLimits, RunCodeTool, _Bridge, _handler_for
from dokimi.treatments.specs import CODE_MODE_KIND, ArmSpecError, combine_specs, content_refs, parse_arm_spec
from dokimi.treatments.tools import ViewSkillTool
from tests.test_agent_runner import _FakeMessage, _FakeToolCall, _scripted_completion
from tests.waiting import fire_timeout_once

FASTCONTEXT = str(Path(__file__).resolve().parent.parent / "data" / "skills" / "fastcontext")
LIMITS = CodeLimits(timeout_sec=20.0, max_inner_calls=50, max_output_chars=4000)


def _supports_code_mode() -> bool:
    if sys.platform != "linux" or os.uname().machine not in ("x86_64", "aarch64"):
        return False
    # Query LANDLOCK_CREATE_RULESET_VERSION without changing this process's policy.
    libc = ctypes.CDLL(None)
    libc.syscall.argtypes = [ctypes.c_long]
    libc.syscall.restype = ctypes.c_long
    return libc.syscall(444, None, ctypes.c_size_t(0), 1) >= 3


@pytest.fixture(scope="module")
def require_code_mode():
    if not _supports_code_mode():
        pytest.skip("Code Mode requires Linux x86-64 or ARM64 with Landlock ABI 3 or newer")


needs_code_mode = pytest.mark.usefixtures("require_code_mode")


class _Echo(Tool):
    name = "echo"
    description = "Echo x back."
    parameters = {"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"]}

    def __init__(self):
        self.seen: list[str] = []

    def call(self, x):
        self.seen.append(x)
        return f"E:{x}"


class _Boom(Tool):
    name = "boom"
    description = "Always fails."

    def call(self):
        raise ValueError("nope")


class _Big(Tool):
    name = "big"
    description = "A large result."

    def call(self):
        return "row\n" * 500  # 2000 characters


class _Long(Tool):
    name = "long"
    description = "A result longer than the probe, cut mid-word."

    def call(self):
        return "word " * 30  # 150 characters; character 60 starts a word, so the character after the probe is a word character


class _Rows(Tool):
    name = "rows"
    description = "Rows with newlines, so the repr differs from the text."

    def call(self):
        return "row\n" * 20


class _Padded(Tool):
    name = "padded"
    description = "A short result with leading and trailing whitespace."

    def call(self):
        return "  ok\n"


class _LeadingNewline(Tool):
    name = "lead"
    description = "A result that starts with a newline."

    def call(self):
        return "\nok"


class _WideLead(Tool):
    name = "wide"
    description = "Leading blanks and a newline push the raw head past the probe; the stripped text fits it."

    def call(self):
        return "   a\nb" + "c" * 55  # 61 raw characters, 58 stripped


class _BlankHead(Tool):
    name = "blank"
    description = "A result whose first 60 characters are all spaces."

    def call(self):
        return " " * 60 + "secret"


def _run(code, tools, limits=LIMITS):
    tool = RunCodeTool(tools, limits)
    text = tool.call(code=code)
    return text, tool.drain()


def test_child_refuses_execution_when_platform_is_unsupported():
    if _supports_code_mode():
        pytest.skip("this host supports Code Mode")
    if sys.platform in ("win32", "darwin"):
        with pytest.raises(ValueError, match="unsupported on"):
            _run("print('ran')", [])
        return
    text, side = _run("print('ran')", [])
    assert side["run"]["status"] == "error"
    assert "Landlock ABI 3 or newer" in text
    assert "ran" not in text


@needs_code_mode
def test_printed_inner_result_reaches_the_model_and_is_recorded():
    text, side = _run("print(echo(x='a'))", [_Echo()])
    assert text == "E:a"
    assert side["run"]["status"] == "ok"
    assert side["run"]["inner_calls"] == 1
    inner = side["inner"][0]
    assert (inner["tool"], inner["arguments"], inner["via"]) == ("echo", {"x": "a"}, "code")
    assert inner["reached_model"] is True


@needs_code_mode
def test_result_kept_in_code_does_not_reach_the_model():
    text, side = _run("print(len(big()))", [_Big()])
    assert text == "2000"
    assert side["inner"][0]["reached_model"] is False
    assert side["run"]["result_chars_internal"] == 2000
    assert side["run"]["result_chars_to_model"] == len("2000")


@needs_code_mode
def test_tool_error_is_raised_in_the_code_and_reported():
    text, side = _run("boom()", [_Boom()])
    assert "[error]" in text and "ValueError: nope" in text
    assert side["run"]["status"] == "error"
    assert side["inner"][0]["error"] == "tool_error"


@needs_code_mode
def test_code_can_catch_a_tool_error_and_go_on():
    text, side = _run("try:\n    boom()\nexcept RuntimeError as exc:\n    print('caught', exc)",
                      [_Boom()])
    assert text == "caught ValueError: nope"
    assert side["run"]["status"] == "ok"


@needs_code_mode
def test_inner_call_budget_refuses_the_calls_past_it():
    code = ("for i in range(3):\n"
            "    try:\n"
            "        print(echo(x=str(i)))\n"
            "    except RuntimeError:\n"
            "        print('refused')")
    text, side = _run(code, [_Echo()], CodeLimits(max_inner_calls=2))
    assert text.splitlines()[:3] == ["E:0", "E:1", "refused"]
    assert side["run"]["denied"] == 1
    assert side["run"]["inner_calls"] == 2


@needs_code_mode
def test_timeout_stops_the_snippet():
    text, side = _run("while True:\n    pass", [], CodeLimits(timeout_sec=1.0))
    assert "[timed out after 1s]" in text
    assert side["run"]["status"] == "timeout"


@needs_code_mode
def test_timeout_preserves_output_already_printed(monkeypatch):
    echo = _Echo()  # its second call comes after the print: the timeout fires then, not at a sandbox's slow start
    fire_timeout_once(monkeypatch, lambda: len(echo.seen) >= 2, what="the second echo", argv_has=code_mode._CHILD)
    text, side = _run("print(echo(x='ready'))\necho(x='printed')\nwhile True:\n    pass", [echo],
                      CodeLimits(timeout_sec=3.0))
    assert text == "E:ready\n[timed out after 3s]"
    assert side["inner"][0]["reached_model"] is True


@needs_code_mode
def test_raw_stdout_does_not_corrupt_the_python_output_report():
    text, side = _run("import os\nprint(echo(x='ready'))\nos.write(1, b'raw')", [_Echo()])
    assert text == "E:ready"
    assert side["run"]["status"] == "ok"
    assert side["inner"][0]["reached_model"] is True


@needs_code_mode
def test_budget_note_does_not_make_unprinted_result_reached():
    code = "one()\ntry:\n    one()\nexcept RuntimeError:\n    pass"
    text, side = _run(code, [_One()], CodeLimits(max_inner_calls=1))
    assert "[1 inner call(s) refused" in text
    assert side["inner"][0]["reached_model"] is False


@needs_code_mode
def test_printed_output_is_capped_and_says_so():
    text, _ = _run("print('x' * 1000)", [], CodeLimits(max_output_chars=50))
    assert text.startswith("x" * 50)
    assert "[output truncated: 1001 chars in total]" in text



@needs_code_mode
def test_sustained_printing_keeps_the_prefix_within_memory_budget():
    limits = CodeLimits(memory_bytes=96 << 20, max_output_chars=50)
    code = "row = 'x' * (1 << 20)\nfor _ in range(128):\n    print(row)"
    text, side = _run(code, [], limits)
    assert side["run"]["status"] == "ok"
    assert side["run"]["stdout_chars"] == 128 * ((1 << 20) + 1)
    assert text.startswith("x" * 50 + "\n[output truncated:")


@needs_code_mode
def test_child_that_exits_without_reporting_is_an_error():
    text, side = _run("import os\nos._exit(3)", [])
    assert side["run"]["status"] == "error"
    assert "[error]\nchild exited with code 3" in text


@needs_code_mode
def test_unknown_inner_tool_name_is_an_error_in_the_code():
    text, side = _run("print(call_tool('nope'))", [_Echo()])
    assert "unknown tool or bad arguments: 'nope'" in text
    assert side["run"]["status"] == "error"



@needs_code_mode
def test_caught_unknown_tool_is_counted_as_an_error(monkeypatch):
    code = "try:\n    call_tool('nope')\nexcept RuntimeError:\n    print('caught')"
    fake, _ = _scripted_completion([
        _FakeMessage(tool_calls=[_FakeToolCall("c1", "run_code", json.dumps({"code": code}))]),
        _FakeMessage(content="done"),
    ])
    monkeypatch.setattr(ar_mod, "chat_completion", fake)

    result = run_agent_loop("q", [RunCodeTool([_Echo()], LIMITS)], model="m", provider="openai")

    outer, inner = result["transcript"]
    assert outer["code"]["status"] == "ok"
    assert (inner["tool"], inner["error"], inner["via"]) == ("nope", "unknown_tool", "code")
    assert result["tool_usage"]["call_errors"]["unknown_tool"] == 1
    assert result["tool_call_count"] == 0



class _ConstrainedEcho(_Echo):
    parameters = {
        "type": "object", "properties": {"x": {"type": "string", "enum": ["valid"]}}, "required": ["x"],
    }

    def call(self, x="default"):
        return super().call(x)


@pytest.mark.parametrize("arguments", ["", "x=123", "x='wrong'"])
@needs_code_mode
def test_code_mode_rejects_inner_arguments_against_the_tool_schema(arguments):
    echo = _ConstrainedEcho()
    text, side = _run(f"echo({arguments})", [echo])
    assert echo.seen == []
    assert "invalid tool arguments" in text
    assert side["inner"][0]["error"] == "malformed_args"


@needs_code_mode
def test_child_does_not_inherit_the_host_environment(monkeypatch):
    monkeypatch.setenv("DOKIMI_CODE_MODE_TEST_SECRET", "s3cret")
    text, _ = _run("import os\nprint(os.environ.get('DOKIMI_CODE_MODE_TEST_SECRET'))", [])
    assert text == "None"



@needs_code_mode
def test_snippet_can_write_in_its_working_directory_only(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("original", encoding="utf-8")
    code = (
        "from pathlib import Path\n"
        "local = Path('local.txt')\n"
        "local.write_text('inside', encoding='utf-8')\n"
        "print(local.read_text(encoding='utf-8'))\n"
        f"try:\n    Path({str(outside)!r}).write_text('changed', encoding='utf-8')\n"
        "except PermissionError:\n    print('blocked')"
    )
    text, side = _run(code, [])
    assert outside.read_text(encoding="utf-8") == "original"
    assert text == "inside\nblocked"
    assert side["run"]["status"] == "ok"


def test_bridge_refuses_a_request_without_the_run_token():
    echo = _Echo()
    bridge = _Bridge({"echo": echo}, max_calls=5)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler_for(bridge))
    serving = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    serving.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
        try:
            conn.request("POST", "/call", body=json.dumps({"tool": "echo", "args": {"x": "a"}}),
                         headers={"X-Run-Token": "wrong"})
            status = conn.getresponse().status
        finally:
            conn.close()
    finally:
        server.shutdown()
        server.server_close()
        serving.join()
    assert status == 403
    assert echo.seen == []




def test_bridge_refuses_oversized_request_from_its_headers():
    bridge = _Bridge({"echo": _Echo()}, max_calls=5)
    with ThreadingHTTPServer(("127.0.0.1", 0), _handler_for(bridge)) as server:
        serving = threading.Thread(target=server.serve_forever, daemon=True)
        serving.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            try:
                conn.request("POST", "/call", headers={
                    "X-Run-Token": bridge.token, "Content-Length": str((1 << 20) + 1),
                })
                conn.sock.shutdown(socket.SHUT_WR)
                assert conn.getresponse().status == 413
            finally:
                conn.close()
        finally:
            server.shutdown()
            serving.join()
    assert bridge.attempts == 0



def test_bridge_rejects_connections_when_all_request_handlers_are_busy(monkeypatch):
    monkeypatch.setattr(code_mode, "_MAX_HANDLERS", 1)
    active = threading.Event()
    release = threading.Event()

    class HeldTool(Tool):
        name = "hold"

        def call(self):
            active.set()
            assert release.wait(5)
            return "finished"

    bridge = _Bridge({"hold": HeldTool()}, max_calls=5)
    with code_mode._BridgeServer(bridge) as server:
        serving = threading.Thread(target=server.serve_forever, daemon=True)
        serving.start()
        port = server.server_address[1]
        first = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        excess = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            first.request("POST", "/call", body='{"tool":"hold"}', headers={"X-Run-Token": bridge.token})
            assert active.wait(5)
            # Refusal can close the socket while the client is still sending the body.
            with pytest.raises((http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError)):
                excess.request("POST", "/call", body='{"tool":"hold"}', headers={"X-Run-Token": bridge.token})
                excess.getresponse()
            release.set()
            assert json.loads(first.getresponse().read()) == {"result": "finished"}
        finally:
            release.set()
            first.close()
            excess.close()
            server.shutdown()
            serving.join()
    assert bridge.attempts == 1


def test_wrapper_advertises_complete_inner_argument_schemas(demo_skill):
    (demo_skill / "topic-a.md").write_text("# Topic A", encoding="utf-8")
    (demo_skill / "topic-b.md").write_text("# Topic B", encoding="utf-8")
    skill = ViewSkillTool(load_skill(demo_skill))
    echo = _Echo()
    description = RunCodeTool([skill, echo]).schema()["function"]["description"]
    assert "topic-a.md" in description and "topic-b.md" in description
    for tool in (skill, echo):
        assert json.dumps(tool.parameters, sort_keys=True) in description


@needs_code_mode
def test_code_arm_runs_the_inner_tool_through_one_model_tool(monkeypatch):
    steps = [
        _FakeMessage(tool_calls=[_FakeToolCall("c1", "run_code", json.dumps({"code": "print(echo(x='hi'))"}))]),
        _FakeMessage(content="done"),
    ]
    fake, _ = _scripted_completion(steps)
    monkeypatch.setattr(ar_mod, "chat_completion", fake)

    result = run_agent_loop("q", [RunCodeTool([_Echo()], LIMITS)], model="m", provider="openai")

    assert result["answer"] == "done"
    outer, inner = result["transcript"]
    assert outer["tool"] == "run_code" and outer["code"]["inner_calls"] == 1
    assert (inner["tool"], inner["via"], inner["iteration"], inner["reached_model"]) == ("echo", "code", 1, True)
    assert result["tool_usage"]["offered_tools"][0]["name"] == "echo"
    assert result["tool_usage"]["tool_call_count_by_name"]["echo"] == 1
    assert result["tool_call_count"] == 1


@needs_code_mode
def test_skill_loaded_inside_code_is_counted_as_loaded(monkeypatch, demo_skill):
    view = ViewSkillTool(load_skill(demo_skill))
    steps = [
        _FakeMessage(tool_calls=[_FakeToolCall("c1", "run_code",
                                              json.dumps({"code": f"print({view.name}())"}))]),
        _FakeMessage(content="done"),
    ]
    fake, _ = _scripted_completion(steps)
    monkeypatch.setattr(ar_mod, "chat_completion", fake)

    result = run_agent_loop("q", [RunCodeTool([view], LIMITS)], model="m", provider="openai")

    assert result["tool_usage"]["skill"]["offered"] is True
    assert result["tool_usage"]["skill"]["loaded"] == [load_skill(demo_skill).name]
    assert result["transcript"][1]["reached_model"] is True


def test_code_mode_spec_wraps_the_rest_of_the_spec():
    (part,) = parse_arm_spec("code-mode:docs+skill:data/skills/fastcontext")
    assert part.kind is CODE_MODE_KIND
    assert part.arg == "docs+skill:data/skills/fastcontext"
    assert part.arm_name("docs+skill:fastcontext") == "code_mode:docs+skill:fastcontext"


def test_code_mode_spec_reports_the_content_it_reads():
    assert content_refs("code-mode:skill:data/skills/fastcontext") == [
        ("skill:data/skills/fastcontext", "data/skills/fastcontext")]


@pytest.mark.parametrize("spec, message", [
    ("code-mode:", "requires a spec"),
    ("code-mode:code-mode:skill:x", "cannot wrap"),
    ("code-mode:docs+code-mode:skill:x", "cannot wrap"),
    ("docs+code-mode:skill:x", "must lead"),
])
def test_malformed_code_mode_spec_is_rejected(spec, message):
    with pytest.raises(ArmSpecError, match=message):
        parse_arm_spec(spec)



@pytest.mark.parametrize(("spec", "arg"), [
    ("agent:local:/tmp/code-mode:guide", "local:/tmp/code-mode:guide"),
    ("mcp:http=https://example.test/?q=x+code-mode:y", "http=https://example.test/?q=x+code-mode:y"),
    ("code-mode:agent:local:/tmp/code-mode:guide", "agent:local:/tmp/code-mode:guide"),
])
def test_code_mode_substring_in_an_arm_argument_is_opaque(spec, arg):
    part, = parse_arm_spec(spec)
    assert part.arg == arg


def test_code_mode_is_not_combined_with_other_parts():
    with pytest.raises(ArmSpecError, match="cannot be combined"):
        combine_specs(["code-mode:skill:x", "docs"])


@needs_code_mode
def test_factory_builds_a_code_arm_over_the_inner_arm():
    treatment = create_treatment(f"code-mode:skill-agent:{FASTCONTEXT}")
    assert isinstance(treatment, CodeModeTreatment)
    assert treatment.name == "code_mode:skill_agent:fastcontext"
    cfg = treatment.prepare("q", "lib")
    assert [t.name for t in cfg.tools] == ["run_code"]
    assert cfg.metadata["arm_kind"] == "code_mode"
    assert cfg.metadata["inner_arm_kind"] == "skill_agent"


@pytest.mark.parametrize("wrapper", ["direct", "plugin", "combined"])
def test_cli_provider_refuses_code_mode_in_wrappers(wrapper, demo_skill, monkeypatch):
    from dokimi.eval.arms_refusals import refuse_cli_arms
    from dokimi.eval.arms_run import ArmsRunConfig
    from dokimi.files import InputError
    from dokimi.plugins import PluginWrappedTreatment
    from dokimi.treatments.arms import BaselineTreatment, CombinedTreatment

    from dokimi.treatments import arms

    monkeypatch.setattr(arms, "require_code_mode", lambda limits: None)
    treatment = create_treatment(f"code-mode:skill-agent:{demo_skill}")
    if wrapper == "plugin":
        treatment = PluginWrappedTreatment(treatment, [])
    elif wrapper == "combined":
        treatment = CombinedTreatment([BaselineTreatment(), treatment])

    with pytest.raises(InputError, match="agentic arm"):
        refuse_cli_arms(ArmsRunConfig(product="p", provider="claude-cli"), [treatment])


@pytest.mark.parametrize("spec", [f"code-mode:skill:{FASTCONTEXT}", "code-mode:baseline", "code-mode:docs"])
def test_code_arm_over_an_arm_without_tools_is_refused(spec):
    with pytest.raises(ValueError, match="offers no tools"):
        create_treatment(spec)


def test_code_arm_refuses_unavailable_landlock_before_answering(monkeypatch):
    from dokimi.eval.arms_run import ArmsRunConfig, run_arms
    from dokimi.eval import arm_runner

    def unavailable(*args, **kwargs):
        return code_mode.process.Completed((), 1, stderr_bytes=b"Landlock unavailable")

    asked = False

    def unexpected(*args, **kwargs):
        nonlocal asked
        asked = True
        raise AssertionError("an unsupported code arm must stop the run before asking a model")

    monkeypatch.setattr(code_mode.process, "run", unavailable)
    monkeypatch.setattr(ar_mod, "chat_completion", unexpected)
    monkeypatch.setattr(arm_runner, "llm_call_with_usage", unexpected)
    with pytest.raises(ValueError, match="Landlock"):
        run_arms(ArmsRunConfig(product="p", provider="openai"),
                 ["baseline", f"code-mode:skill-agent:{FASTCONTEXT}"], [{"question": "q"}])
    assert not asked


def test_failed_code_preparation_keeps_its_arm_kind(monkeypatch):
    from dokimi.eval.arm_runner import _static_arm_kind
    from dokimi.plugins import PluginWrappedTreatment
    from dokimi.treatments import arms

    monkeypatch.setattr(arms, "require_code_mode", lambda limits: None)
    treatment = create_treatment(f"code-mode:skill-agent:{FASTCONTEXT}")
    assert _static_arm_kind(PluginWrappedTreatment(treatment, [])) == {"arm_kind": "code_mode"}


class _One(Tool):
    name = "one"
    description = "Answers 1."

    def call(self):
        return "1"


def test_inner_call_in_flight_at_timeout_is_recorded(monkeypatch):
    active = threading.Event()
    release = threading.Event()

    class HeldTool(Tool):
        name = "hold"

        def call(self):
            active.set()
            assert release.wait(5)
            return "finished"

    def timeout_after_admission(argv, **kwargs):
        endpoint = urlsplit(argv[4])
        conn = http.client.HTTPConnection(endpoint.hostname, endpoint.port, timeout=5)
        try:
            conn.request("POST", endpoint.path, body='{"tool":"hold"}', headers={"X-Run-Token": argv[5]})
            assert active.wait(5)
        finally:
            conn.close()
        return code_mode.process.Completed(tuple(argv), code_mode.process.TIMEOUT_RC, timed_out=True)

    close = _Bridge.close

    def close_and_release(bridge):
        close(bridge)
        release.set()

    monkeypatch.setattr(code_mode.process, "run", timeout_after_admission)
    monkeypatch.setattr(_Bridge, "close", close_and_release)
    _, side = _run("hold()", [HeldTool()])
    assert side["run"]["status"] == "timeout"
    assert [(r["tool"], r["result_chars"]) for r in side["inner"]] == [("hold", len("finished"))]



def test_closed_bridge_rejects_queued_calls_and_keeps_the_running_call():
    running = threading.Event()
    release = threading.Event()
    queued = threading.Event()
    echo = _Echo()

    class HeldTool(Tool):
        name = "hold"

        def call(self):
            running.set()
            assert release.wait(5), "close waited for the active call before refusing admission"
            return "finished"

    bridge = _Bridge({"hold": HeldTool(), "echo": echo}, max_calls=5)

    def queued_call():
        queued.set()
        return bridge.handle("echo", {"x": "late"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        active = pool.submit(bridge.handle, "hold", {})
        try:
            assert running.wait(5)
            waiting = pool.submit(queued_call)
            assert queued.wait(5)
            bridge.close()
        finally:
            release.set()
        assert active.result(timeout=5) == {"result": "finished"}
        assert waiting.result(timeout=5) == {"error": "the run has finished"}
    assert echo.seen == []


@needs_code_mode
def test_short_result_inside_longer_output_does_not_count_as_reached():
    text, side = _run("one()\nprint('found 10 rows')", [_One()])
    assert text == "found 10 rows"
    assert side["inner"][0]["reached_model"] is False


@needs_code_mode
def test_code_arm_with_no_inner_call_uses_no_tool(monkeypatch):
    steps = [
        _FakeMessage(tool_calls=[_FakeToolCall("c1", "run_code", json.dumps({"code": "print(1 + 1)"}))]),
        _FakeMessage(content="done"),
    ]
    fake, _ = _scripted_completion(steps)
    monkeypatch.setattr(ar_mod, "chat_completion", fake)

    result = run_agent_loop("q", [RunCodeTool([_Echo()], LIMITS)], model="m", provider="openai")

    assert result["tool_usage"]["used_any_tool"] is False
    assert result["tool_usage"]["tool_call_count_by_name"] == {"echo": 0}
    assert result["tool_call_count"] == 0


@needs_code_mode
def test_skill_read_inside_code_but_not_printed_is_not_loaded(monkeypatch, demo_skill):
    view = ViewSkillTool(load_skill(demo_skill))
    steps = [
        _FakeMessage(tool_calls=[_FakeToolCall("c1", "run_code",
                                              json.dumps({"code": f"{view.name}()\nprint('nothing')"}))]),
        _FakeMessage(content="done"),
    ]
    fake, _ = _scripted_completion(steps)
    monkeypatch.setattr(ar_mod, "chat_completion", fake)

    result = run_agent_loop("q", [RunCodeTool([view], LIMITS)], model="m", provider="openai")

    assert result["tool_usage"]["skill"]["loaded"] == []
    assert result["tool_usage"]["skill"]["first_turn_loaded"] == []
    assert result["tool_usage"]["skill"]["selected"] is None
    # The read ran, so it is a call in every count; only ``loaded`` needs the text to have been printed.
    assert result["tool_usage"]["skill"]["called"] is True
    assert result["tool_usage"]["skill"]["call_count"] == 1
    assert result["tool_usage"]["skill"]["first_call_iteration"] == 1
    assert result["tool_usage"]["tool_call_count_by_name"][view.name] == 1
    assert result["tool_call_count"] == 1


@needs_code_mode
def test_result_longer_than_the_probe_is_reached_when_printed_whole():
    text, side = _run("print(long())", [_Long()])
    assert text == ("word " * 30).strip()
    assert side["inner"][0]["reached_model"] is True


@needs_code_mode
def test_padded_short_result_is_reached_when_printed():
    text, side = _run("print(padded())", [_Padded()])
    assert text == "ok"
    assert side["inner"][0]["reached_model"] is True


@needs_code_mode
def test_padded_result_printed_inside_a_longer_line_is_reached():
    text, side = _run("print('got', padded())", [_Padded()])
    assert text == "got   ok"
    assert side["inner"][0]["reached_model"] is True


@needs_code_mode
def test_leading_newline_inside_a_container_is_reached_through_its_repr():
    text, side = _run("print({'k': lead()})", [_LeadingNewline()])
    assert side["inner"][0]["reached_model"] is True


@needs_code_mode
def test_repr_match_uses_the_raw_length_when_the_stripped_result_fits_the_probe():
    text, side = _run("print({'k': wide()})", [_WideLead()])
    assert side["inner"][0]["reached_model"] is True


@needs_code_mode
def test_unprinted_result_with_a_blank_head_is_not_reached_by_a_run_of_spaces():
    text, side = _run("blank()\nprint('a' + ' ' * 80 + 'b')", [_BlankHead()])
    assert text == "a" + " " * 80 + "b"
    assert side["inner"][0]["reached_model"] is False


@needs_code_mode
def test_result_printed_inside_a_container_is_reached_through_its_repr():
    text, side = _run("print({'k': rows()})", [_Rows()])
    assert "row\\nrow" in text
    assert side["inner"][0]["reached_model"] is True


@needs_code_mode
def test_skill_printed_in_full_through_the_loop_counts_as_loaded(monkeypatch):
    view = ViewSkillTool(load_skill(FASTCONTEXT))
    steps = [
        _FakeMessage(tool_calls=[_FakeToolCall("c1", "run_code",
                                              json.dumps({"code": f"print({view.name}())"}))]),
        _FakeMessage(content="done"),
    ]
    fake, _ = _scripted_completion(steps)
    monkeypatch.setattr(ar_mod, "chat_completion", fake)

    result = run_agent_loop("q", [RunCodeTool([view], LIMITS)], model="m", provider="openai")

    assert result["tool_usage"]["skill"]["loaded"] == [load_skill(FASTCONTEXT).name]
    assert result["transcript"][1]["reached_model"] is True


class _MixedQuotes(Tool):
    name = "quoted_rows"

    def call(self):
        return "can't\n" * 12 + '"quoted"'


@needs_code_mode
def test_printed_repr_uses_quote_style_of_the_entire_result():
    text, side = _run("print({'rows': quoted_rows()})", [_MixedQuotes()])
    assert text == repr({"rows": _MixedQuotes().call()})
    assert side["inner"][0]["reached_model"] is True


@needs_code_mode
def test_code_arm_skill_load_rate_counts_loaded_reads_not_calls(monkeypatch, demo_skill):
    view = ViewSkillTool(load_skill(demo_skill))
    steps = [
        _FakeMessage(tool_calls=[_FakeToolCall("c1", "run_code",
                                              json.dumps({"code": f"{view.name}()\nprint('nothing')"}))]),
        _FakeMessage(content="done"),
    ]
    fake, _ = _scripted_completion(steps)
    monkeypatch.setattr(ar_mod, "chat_completion", fake)
    result = run_agent_loop("q", [RunCodeTool([view], LIMITS)], model="m", provider="openai")
    arm = {"agentic": True, "tool_call_count": result["tool_call_count"],
           "iterations": result["iterations"], "tool_usage": result["tool_usage"]}

    record = {"question_id": "q1", "arms": {"code_mode:demo": arm}}
    usage = summarize_agentic_usage([record])["code_mode:demo"]

    assert usage["skill_called_n"] == 1
    assert usage["skill_loaded_n"] == 0
    assert usage["skill_load_rate"] == 0.0


@needs_code_mode
def test_code_arm_skill_calls_leave_out_other_tools(monkeypatch, demo_skill):
    view = ViewSkillTool(load_skill(demo_skill))
    steps = [
        _FakeMessage(tool_calls=[_FakeToolCall("c1", "run_code",
                                              json.dumps({"code": f"{view.name}()\nquoted_rows()"}))]),
        _FakeMessage(content="done"),
    ]
    fake, _ = _scripted_completion(steps)
    monkeypatch.setattr(ar_mod, "chat_completion", fake)
    result = run_agent_loop("q", [RunCodeTool([view, _MixedQuotes()], LIMITS)], model="m", provider="openai")
    arm = {"agentic": True, "tool_call_count": result["tool_call_count"],
           "iterations": result["iterations"], "tool_usage": result["tool_usage"]}

    record = {"question_id": "q1", "arms": {"code_mode:demo": arm}}
    usage = summarize_agentic_usage([record])["code_mode:demo"]

    assert result["tool_call_count"] == 2
    assert usage["skill_called_n"] == 1
    assert usage["avg_skill_calls"] == 1.0
