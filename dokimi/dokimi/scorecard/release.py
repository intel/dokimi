# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run the four free release checks in the AI-Ready checklist."""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
import sysconfig
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from dokimi import process
from dokimi.agent_run.checker import SYSTEM_ENV, venv_bin
from dokimi.files import InputError

from .release_blocks import quickstart_block
from .release_sources import EvidenceError, is_html_document, page_lead, read_source, source_url
from .run_output import joined, log_tail

_ENV_ERROR = re.compile(
    r"proxy\s*error|connecttimeout|connection (?:refused|timed out|broken)|certificate verify failed|"
    r"temporary failure in name resolution|could not resolve host|network is unreachable|"
    r"(?:missing|no) (?:available |required )?(?:gpu|docker)|no cuda-capable device|"
    r"cannot connect to the docker daemon|(?:gpu|docker) (?:is )?not available",
    re.I,
)
_RETIRED = re.compile(
    r"\b(?:deprecated|retired|retirement|(?:is(?: now)?|has been) archived|superseded|"
    r"no longer maintained|replaced (?:by|with))\b", re.I,
)
_ARCHIVED_TITLE = re.compile(r"archived(?:\s*:|[.!]?$)", re.I)
_WARNING = re.compile(r"\b(\w*Warning):")
_IMPORT_WITH_WARNINGS = r"""
import importlib
import sys
import warnings

def format_warning(message, category, filename, lineno, line=None):
    text = " ".join(str(message).split())
    return f"{category.__name__}: {text}\n"

warnings.formatwarning = format_warning
importlib.import_module(sys.argv[1])
"""
_CMD_GUARD = 'if not "%errorlevel%"=="0" exit %errorlevel%'
_CMD_GROUP = re.compile(r"^(?:\(|if\b|for\b|else\b)", re.I)
_CMD_QUOTED = re.compile(r'\^.|"[^"]*"')
_RUN_POWERSHELL = """
$text = [IO.File]::ReadAllText('quickstart.ps1')
$tokens = $null
$parseErrors = $null
$root = [System.Management.Automation.Language.Parser]::ParseInput($text, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors) { throw ($parseErrors | Out-String) }
$guard = '; if (-not $?) { exit 1 }'
foreach ($statement in ($root.EndBlock.Statements | Sort-Object { $_.Extent.EndOffset } -Descending)) {
    $text = $text.Insert($statement.Extent.EndOffset, $guard)
}
$ErrorActionPreference = 'Stop'
& ([scriptblock]::Create($text))
if (-not $?) { exit 1 }
"""


def checks(spec: dict[str, Any], base: Path, *, runner: process.Runner = process.run) -> dict[str, Any]:
    require_package_readmes(spec)
    items = [item.record() for item in _items(spec, base, runner)]
    for missing in ("pages", "docs_files"):
        if not spec.get(missing):
            items.append({"action": 4, "item": missing, "status": "INCONCLUSIVE", "reason": "no items declared"})
    for action in range(1, 5):
        if not any(row["action"] == action for row in items):
            items.append({"action": action, "item": "release evidence", "status": "INCONCLUSIVE", "reason": "no items declared"})
    return {"product": spec["product"], "profile": spec["profile"], "items": items,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "actions": {str(action): _status([r for r in items if r["action"] == action]) for action in range(1, 5)}}


def check_items(spec: dict, base: Path, action: int, item: str, *, runner: process.Runner = process.run) -> list[dict]:
    require_package_readmes(spec)
    selected = [candidate for candidate in _items(spec, base, runner) if (candidate.action, candidate.name) == (action, item)]
    if not selected:
        raise InputError("release specification has no matching item")
    return [candidate.record() for candidate in selected]


def _items(spec: dict, base: Path, runner: process.Runner) -> Iterator[_ReleaseItem]:
    if setup := spec.get("quickstart"):
        yield _ReleaseItem(1, "install and quickstart as pasted", partial(_install, setup, base, runner),
                           setup["install"]["source"])
    if spec.get("retirements") == []:
        yield _ReleaseItem(2, "retirement list", None)
    for item in spec.get("retirements", []):
        yield from _retirement_items(item, base, runner)
    for item in spec.get("listings", []):
        yield _ReleaseItem(3, item["id"], partial(_listing, item, base), item["source"])
    for item in spec.get("pages", []):
        yield _ReleaseItem(4, item["id"], partial(_page, item, base), item["source"])
    for name, path in spec.get("docs_files", {}).items():
        yield _ReleaseItem(4, name, partial(_text_file, path, base), path)


@dataclass(frozen=True)
class _ReleaseItem:
    action: int
    name: str
    execute: Callable[[], list[dict[str, Any]] | None] | None
    source: str | None = None

    def record(self) -> dict[str, Any]:
        row: dict[str, Any] = {"action": self.action, "item": self.name}
        if self.source:
            try:
                source_url(self.source)  # Do not copy invalid or credential-bearing URLs.
            except EvidenceError:
                pass
            else:
                row["location"] = self.source
        if self.execute is None:
            return {**row, "status": "PASS", "reason": "no retirements declared"}
        try:
            page_checks = self.execute()
        except EvidenceError as exc:
            return {**row, **_failure(exc)}
        except OSError:
            return {**row, "status": "INCONCLUSIVE", "reason": "could not launch or prepare check"}
        if page_checks is None:
            return {**row, "status": "PASS"}
        status = _status(page_checks)
        first = next(check for check in page_checks if check["status"] == status)
        return {**row, **{key: value for key, value in first.items() if key != "check"}, "checks": page_checks}


def _failure(exc: EvidenceError) -> dict[str, Any]:
    result: dict[str, Any] = {}
    if exc.location:
        result["location"] = exc.location
    if exc.http_status is not None:
        result["http_status"] = exc.http_status
    result = {**result, "status": exc.status, "reason": str(exc)}
    if exc.log_tail:
        result["log_tail"] = exc.log_tail
    return result


def _status(items: list[dict[str, Any]]) -> str:
    return next((status for status in ("FAIL", "INCONCLUSIVE", "PASS") if any(r["status"] == status for r in items)), "INCONCLUSIVE")


def _install(spec: dict[str, Any], base: Path, runner: process.Runner) -> None:
    if spec.get("workaround"):
        raise EvidenceError("FAIL", "install or quickstart required a workaround")
    texts = {phase: _fenced_source(spec[phase], base) for phase in ("install", "run")}
    with tempfile.TemporaryDirectory(prefix="dokimi-release-") as tmp:
        workspace = Path(tmp)
        shell = _selected_shell(spec)
        commands = [_command(text, spec[phase].get("language"), workspace, phase, shell) for phase, text in texts.items()]
        env, _ = _venv(workspace, runner)
        if preflight := spec.get("preflight"):
            probe = runner(preflight, cwd=workspace, env=env, timeout=30)
            if not probe.ok:
                raise EvidenceError("INCONCLUSIVE", "required release hardware or environment is unavailable",
                                    log_tail=_output_tail(probe, workspace))
        _quickstart_command(commands, workspace, env, runner, spec)


def _fenced_source(item: dict[str, Any], base: Path) -> str:
    source = item["source"]
    content = read_source(source, base)
    try:
        return quickstart_block(source, content, item["block"])
    except EvidenceError as exc:
        exc.location = source
        raise


def _selected_shell(spec: dict[str, Any]) -> str:
    return spec.get("shell") or ("cmd" if os.name == "nt" else "sh")


def _command(text: str, language: str | None, workspace: Path, phase: str, shell: str) -> str:
    """The shell text of a published block: a Python block is written to a file and run by the environment's `python`.

    The file is named by its absolute path, quoted for ``shell``, since an install block may have changed directory."""
    if language is None:
        return text
    if language != "python":
        raise InputError(f"quickstart/{phase}/language: {language!r} is not supported; use python or omit it (#1996)")
    path = workspace / f"quickstart-{phase}.py"
    path.write_text(text, encoding="utf-8", errors="replace")
    if shell == "cmd":
        return f'python "{path}"'
    if shell == "powershell":
        return "python '" + str(path).replace("'", "''") + "'"
    return f"python {shlex.quote(str(path))}"


def _venv(workspace: Path, runner: process.Runner) -> tuple[process.Env, Path]:
    venv = workspace / "venv"
    home = workspace / "home"
    home.mkdir()
    settings = {"HOME": str(home), "USERPROFILE": str(home), "PIP_NO_INPUT": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1",
                "PYTHONNOUSERSITE": "1", "VIRTUAL_ENV": str(venv)}
    env = process.Env.only(SYSTEM_ENV, settings)
    created = runner([sys.executable, "-m", "venv", str(venv)], cwd=workspace, env=env, timeout=120)
    if not created.ok:
        raise EvidenceError("INCONCLUSIVE", "could not create clean Python environment",
                            log_tail=_output_tail(created, workspace))
    bindir = venv_bin(venv)
    interpreter = bindir / ("python.exe" if os.name == "nt" else "python")
    env = process.Env.only(SYSTEM_ENV, {**settings, "PATH": os.pathsep.join([str(bindir), *_host_path()])})
    return env, interpreter


def _host_path() -> list[str]:
    """Keep host tools without inheriting console scripts from other Python environments."""
    active_roots = {Path(root).resolve() for key in ("VIRTUAL_ENV", "CONDA_PREFIX") if (root := os.environ.get(key))}
    user_scripts = Path(sysconfig.get_path("scripts", scheme=sysconfig.get_preferred_scheme("user"))).resolve()
    paths = []
    for entry in os.environ.get("PATH", os.defpath).split(os.pathsep):
        path = Path(entry)
        if not path.is_absolute():
            continue
        resolved = path.resolve()
        if resolved == user_scripts:
            continue
        if any(parent in active_roots or (parent / "pyvenv.cfg").is_file() or (parent / "conda-meta" / "history").is_file()
               for parent in (resolved, *resolved.parents)):
            continue
        paths.append(entry)
    return paths


def _quickstart_command(commands: list[str], workspace: Path, env: process.Env,
                        runner: process.Runner, spec: dict[str, Any]) -> None:
    selected = _selected_shell(spec)
    phase = workspace / "quickstart-started"
    env = replace(env, set={**env.set, "DOKIMI_RELEASE_PHASE": str(phase)})
    install, quickstart = commands
    shell_input = None
    if selected == "cmd":
        # Stdin uses interactive syntax, including single-percent FOR variables
        # and returning from batch shims discovered through PATH/PATHEXT.
        argv = ["cmd", "/d", "/q", "/k", "prompt $"]
        text = _cmd_script([install, '>"%DOKIMI_RELEASE_PHASE%" echo run', quickstart])
        try:
            shell_input = text.encode("oem" if os.name == "nt" else "utf-8")
        except UnicodeEncodeError as exc:
            raise EvidenceError("INCONCLUSIVE", "cmd cannot encode the published commands in the OEM code page") from exc
    elif selected == "powershell":
        script = workspace / "quickstart.ps1"
        start = "[IO.File]::WriteAllText($env:DOKIMI_RELEASE_PHASE, 'run')"
        script.write_text("\n".join([install, start, quickstart]), encoding="utf-8-sig")
        # Run the published commands in memory, as when pasted into a session.
        argv = ["powershell", "-NoProfile", "-NonInteractive", "-Command", _RUN_POWERSHELL]
    else:
        argv = [selected, "-e", "-c", "\n".join([install, ': > "$DOKIMI_RELEASE_PHASE"', quickstart])]
    result = runner(argv, cwd=workspace, env=env, timeout=600, input=shell_input)
    if phase.is_file():
        _require_success(result, "documented quickstart", workspace, infer_environment=False, location=spec["run"]["source"])
    else:
        source = spec["install"]["source"]
        _require_success(result, "documented install", workspace, location=source)
        raise EvidenceError("FAIL", "install ended before the documented quickstart ran", location=source,
                            log_tail=_output_tail(result, workspace))


def _cmd_script(commands: list[str]) -> str:
    """Check status between logical lines without interrupting continuations or groups."""
    lines = []
    continued = ""
    depth = 0
    for line in "\n".join(commands).splitlines():
        lines.append(line)
        carets = len(line) - len(line.rstrip("^"))
        if carets % 2:
            continued += line[:-1]
            continue
        syntax = _CMD_QUOTED.sub("", continued + line).lstrip(" @")
        continued = ""
        if syntax.startswith(")"):
            depth = max(0, depth - 1)
            syntax = syntax[1:].lstrip()
        if syntax.rstrip().endswith("(") and _CMD_GROUP.match(syntax):
            depth += 1
        if line.strip() and depth == 0:
            lines.append(_CMD_GUARD)
    return "\r\n".join([*lines, "exit 0", ""])


def _require_success(result: process.Completed, name: str, workspace: Path, *, infer_environment: bool = True,
                     location: str | None = None) -> None:
    if result.ok:
        return
    tail = _output_tail(result, workspace)
    if result.timed_out or (infer_environment and _ENV_ERROR.search(result.stderr + result.stdout)):
        raise EvidenceError("INCONCLUSIVE", f"environment failed during {name}", location=location, log_tail=tail)
    raise EvidenceError("FAIL", f"{name} exited {result.returncode}", location=location, log_tail=tail)


def _output_tail(result: process.Completed, workspace: Path) -> str:
    """The end of stdout then stderr, the workspace path replaced; empty, so no row field, when the run printed nothing
    (automation.md, `quickstart`)."""
    return log_tail(joined(result.stdout, result.stderr), workspaces=(str(workspace), str(workspace.resolve())))


def _pypi_status_source(item: dict[str, Any]) -> str:
    return item.get("simple_api") or f"https://pypi.org/simple/{quote(item['package'], safe='')}/"


def _pypi_status(item: dict[str, Any], base: Path) -> None:
    data = _json(read_source(_pypi_status_source(item), base, accept="application/vnd.pypi.simple.v1+json"))
    status = data.get("project-status", {})
    if not isinstance(status, dict) or status.get("status") not in ("archived", "deprecated"):
        raise EvidenceError("FAIL", "PyPI has no archived or deprecated project status")


def _banner(item: dict[str, Any], location: str, base: Path) -> None:
    title, lead = page_lead(read_source(item[location], base))
    contents = f"{title} {lead}"
    retires = _RETIRED.search(contents) or _ARCHIVED_TITLE.match(title)
    if not retires or item["successor"].casefold() not in contents.casefold():
        raise EvidenceError("FAIL", "opening text needs a retirement banner naming the successor")


def _warning(item: dict[str, Any], runner: process.Runner) -> None:
    with tempfile.TemporaryDirectory(prefix="dokimi-retired-") as tmp:
        work = Path(tmp)
        env, interpreter = _venv(work, runner)
        installed = runner([interpreter, "-m", "pip", "install", "--", f"{item['package']}=={item['final_version']}"],
                           cwd=work, env=env, timeout=600)
        _require_success(installed, "final release install", work)
        imported = runner([interpreter, "-W", "always", "-c", _IMPORT_WITH_WARNINGS, item["module"]], cwd=work, env=env, timeout=60)
        _require_success(imported, "import of final release", work)
        successor = item["successor"].casefold()
        if not any(_retirement_warning(line, successor) for line in imported.stderr.splitlines()):
            raise EvidenceError("FAIL", "final release import emitted no warning naming the successor",
                                log_tail=_output_tail(imported, work))


def _retirement_warning(line: str, successor: str) -> bool:
    marker = _WARNING.search(line)
    if marker is None:
        return False
    message = line[marker.end():]
    retires = marker[1] in {"DeprecationWarning", "PendingDeprecationWarning"} or _RETIRED.search(message)
    return bool(retires) and successor in message.casefold()


def require_package_readmes(spec: dict[str, Any]) -> None:
    """Refuse a package retirement without the README the `retirements` item of docs/start/automation.md requires."""
    for index, item in enumerate(spec.get("retirements", [])):
        if item.get("scope") != "module" and "readme" not in item:
            raise InputError(f'retirements/{index}: readme is required unless scope is "module"')


def _retirement_items(item: dict[str, Any], base: Path, runner: process.Runner) -> Iterator[_ReleaseItem]:
    if item.get("scope") == "module":
        name = item["module"]  # The package goes on: its PyPI status and README stay current.
    else:
        name = item["package"]
        yield _ReleaseItem(2, f"{name} PyPI status", partial(_pypi_status, item, base), _pypi_status_source(item))
        yield _ReleaseItem(2, f"{name} readme banner", partial(_banner, item, "readme", base), item["readme"])
    yield _ReleaseItem(2, f"{name} docs banner", partial(_banner, item, "docs", base), item["docs"])
    yield _ReleaseItem(2, f"{name} import warning", partial(_warning, item, runner))


def _json(text: str) -> dict[str, Any]:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise EvidenceError("FAIL", "listing data is not valid JSON") from exc
    if not isinstance(data, dict):
        raise EvidenceError("FAIL", "listing data must be a JSON object")
    return data


def _listing(item: dict[str, Any], base: Path) -> None:
    text = read_source(item["source"], base)
    if item.get("fields"):
        data = _json(text)
        failed = [name for name, value in item["fields"].items() if not _same_json_scalar(_field(data, name), value)]
        if failed:
            raise EvidenceError("FAIL", "metadata differs for " + ", ".join(sorted(failed)))
    if item.get("contains") and not all(value.casefold() in text.casefold() for value in item["contains"]):
        raise EvidenceError("FAIL", "listing omits expected text")


def _field(data: Any, path: str) -> Any:
    for key in path.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _same_json_scalar(observed: Any, expected: Any) -> bool:
    return isinstance(observed, bool) == isinstance(expected, bool) and observed == expected


def _page(item: dict[str, Any], base: Path) -> list[dict[str, Any]]:
    """Run the title, lead and Markdown copy checks of a page (docs/start/automation.md, `pages`)."""
    source = item["source"]
    try:
        title, lead = page_lead(read_source(source, base), item.get("lead_lines", 5))
    except EvidenceError as exc:
        titled = opened = _failure(exc)
    else:
        titled = _phrases(item["title"], title, "page title omits expected words", source)
        opened = _phrases(item["lead"], lead, "page opening omits the current answer", source)
    try:
        _text_file(item["markdown"], base)
    except EvidenceError as exc:
        copy = _failure(exc)
    else:
        copy = {"status": "PASS"}
    return [{"check": "title", **titled}, {"check": "lead", **opened}, {"check": "markdown", **copy}]


def _phrases(expected: list[str], text: str, reason: str, source: str) -> dict[str, Any]:
    if all(t.casefold() in text.casefold() for t in expected):
        return {"status": "PASS"}
    return {"location": source, "status": "FAIL", "reason": reason}


def _text_file(path: str, base: Path) -> None:
    text = read_source(path, base, accept="text/plain, text/markdown")
    if not text.strip() or is_html_document(text):
        raise EvidenceError("FAIL", "expected a nonempty text or Markdown response", location=path)
