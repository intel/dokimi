# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A failed run keeps the end of its output in the row's `log_tail` (docs/start/automation.md, `quickstart`).

The contract under test: "When a run fails (the preflight, the creation of the Python environment, the install or the
quickstart), its row keeps the end of the output in `log_tail`: the last 15 lines of stdout then stderr, ... each line
cut at 500 characters, with URL credentials replaced by `***` and the run's temporary workspace path by `<workspace>`.
A run that printed nothing has no `log_tail`. The text output prints the kept lines under the row."
"""

import json
import os
import shutil
from functools import partial
from pathlib import Path

import pytest

from dokimi import process
from dokimi.artifacts import load_artifact
from dokimi.cli import parse_args
from dokimi.scorecard.build import Evidence, Inputs, build
from dokimi.scorecard.install import create, golden_check
from dokimi.scorecard.record_findings import verify_release_item
from dokimi.scorecard.release import check_items
from dokimi.scorecard.run_output import LINE_CUT, WORKSPACE, log_tail
from tests.fast_venv import without_pip
from tests.release_cli import run_release_check

POSIX_SHELL = pytest.mark.skipif(os.name == "nt" or not shutil.which("sh"), reason="this quickstart documents a POSIX shell")
ITEM = "install and quickstart as pasted"
# A published quickstart whose run block prints to both streams, then fails as a stray `"""` makes a Python example fail.
QUICKSTART = """# Quick start

Install:

```sh
echo "installing example"
```

Run:

```sh
echo "step 1: import example"
echo "warning: no GPU found, using CPU" >&2
echo "step 2: compute"
printf 'Traceback (most recent call last):\\n  File "<stdin>", line 1\\nSyntaxError: unterminated triple-quoted string literal (detected at line 12)\\n' >&2
exit 1
```
"""
SPEC = {"product": "example", "profile": "Linux CPU", "quickstart": {
    "install": {"source": "quickstart.md", "block": 1}, "run": {"source": "quickstart.md", "block": 2}}}
KEPT = ("installing example\nstep 1: import example\nstep 2: compute\nwarning: no GPU found, using CPU\n"
        'Traceback (most recent call last):\n  File "<stdin>", line 1\n'
        "SyntaxError: unterminated triple-quoted string literal (detected at line 12)")


def _quickstart_row(record):
    [row] = [row for row in record["items"] if row["action"] == 1]
    return row


@POSIX_SHELL
def test_a_failed_quickstart_keeps_stdout_then_stderr_and_prints_them_under_its_row(tmp_path, monkeypatch, capsys):
    """automation.md, `quickstart`: the row keeps "the last 15 lines of stdout then stderr" and "The text output prints
    the kept lines under the row"; the status, reason and location read as before."""
    (tmp_path / "quickstart.md").write_text(QUICKSTART, encoding="utf-8")
    code, record = run_release_check(monkeypatch, tmp_path, SPEC, without_pip)
    assert code == 1
    assert _quickstart_row(record) == {"action": 1, "item": ITEM, "location": "quickstart.md", "status": "FAIL",
                                       "reason": "documented quickstart exited 1", "log_tail": KEPT}
    printed = capsys.readouterr().out.splitlines()
    assert printed[:8] == [f"1 FAIL {ITEM} (documented quickstart exited 1)", *(f"  | {line}" for line in KEPT.splitlines())]
    assert printed[8] == "4 INCONCLUSIVE pages (no items declared)"


@POSIX_SHELL
def test_a_python_block_traceback_names_the_workspace_placeholder(tmp_path, monkeypatch):
    """automation.md, `quickstart`: "the run's temporary workspace path" reads `<workspace>`, so the traceback of a
    `language: python` block names `<workspace>/quickstart-run.py` and no local temporary directory."""
    (tmp_path / "quickstart.md").write_text("```sh\ntrue\n```\n\n```python\nimport sys\nsys.exit(missing)\n```\n",
                                            encoding="utf-8")
    spec = {**SPEC, "quickstart": {**SPEC["quickstart"], "run": {"source": "quickstart.md", "block": 2, "language": "python"}}}
    code, record = run_release_check(monkeypatch, tmp_path, spec, without_pip)
    row = _quickstart_row(record)
    assert (code, row["status"], row["reason"]) == (1, "FAIL", "documented quickstart exited 1")
    assert f'File "{WORKSPACE}{os.sep}quickstart-run.py", line 2' in row["log_tail"]
    assert "dokimi-release-" not in row["log_tail"]


@POSIX_SHELL
def test_a_quickstart_that_passes_keeps_no_output(tmp_path, monkeypatch):
    """automation.md, `quickstart`: only a run that fails keeps its output; a passing row has no `log_tail`."""
    (tmp_path / "quickstart.md").write_text("```sh\necho installing\n```\n\n```sh\necho step 1\necho note >&2\n```\n",
                                            encoding="utf-8")
    code, record = run_release_check(monkeypatch, tmp_path, SPEC, without_pip)
    assert (code, _quickstart_row(record)) == (3, {"action": 1, "item": ITEM, "location": "quickstart.md", "status": "PASS"})


def _fake(outputs, *, started=True, timeouts=None):
    """A runner: ``outputs`` maps "venv", "preflight", "shell", "pip" or "import" to (returncode, stdout, stderr, timed_out).

    Each step's timeout is noted in ``timeouts`` when given."""
    def run(argv, *, cwd, env, timeout, **kwargs):
        argv = [str(arg) for arg in argv]
        step = ("venv" if argv[1:3] == ["-m", "venv"] else "preflight" if argv[0] == "probe" else "pip" if "pip" in argv
                else "import" if "-W" in argv else "shell")
        if timeouts is not None:
            timeouts[step] = timeout
        if step == "shell" and started:
            Path(env.set["DOKIMI_RELEASE_PHASE"]).touch()
        returncode, stdout, stderr, timed_out = outputs.get(step, (0, "", "", False))
        stdout, stderr = (text.replace("{cwd}", str(cwd)).encode() for text in (stdout, stderr))
        return process.Completed(tuple(argv), returncode, stdout, stderr, timed_out)
    return run


def _row(tmp_path, outputs, *, started=True, timeouts=None, **fields):
    (tmp_path / "quickstart.md").write_text("```sh\necho install\n```\n\n```sh\necho run\n```\n", encoding="utf-8")
    [row] = check_items({**SPEC, "quickstart": {**SPEC["quickstart"], **fields}}, tmp_path, 1, ITEM,
                        runner=_fake(outputs, started=started, timeouts=timeouts))
    return row


@pytest.mark.parametrize(("stdout", "stderr", "kept"), [
    ("one\ntwo\n", "", "one\ntwo"), ("", "oops\n", "oops"), ("out\n", "err\n", "out\nerr"), ("", "", None),
    ("  \n", "\n", None),
], ids=["stdout", "stderr", "both", "nothing", "blank"])
def test_a_failed_quickstart_keeps_either_stream_and_no_field_when_nothing_was_printed(tmp_path, stdout, stderr, kept):
    """automation.md, `quickstart`: "stdout then stderr"; "A run that printed nothing has no `log_tail`"."""
    row = _row(tmp_path, {"shell": (2, stdout, stderr, False)})
    assert (row["status"], row["reason"]) == ("FAIL", "documented quickstart exited 2")
    assert row.get("log_tail", None) == kept
    assert ("log_tail" in row) == (kept is not None)


def test_stderr_after_unterminated_stdout_starts_its_own_line(tmp_path):
    """automation.md, `quickstart`: "the last 15 lines of stdout then stderr": stdout that ends without a newline does not
    take the first stderr line into its own, which the 500-character cut would then drop with the diagnostic."""
    row = _row(tmp_path, {"shell": (1, "x" * 500, "ImportError: example\n", False)})
    assert row["log_tail"] == "x" * 500 + "\nImportError: example"
    row = _row(tmp_path, {"shell": (1, "x" * 501, "ImportError: example\n", False)})
    assert row["log_tail"] == "x" * 500 + LINE_CUT + "\nImportError: example"


def test_a_passing_preflight_lets_the_quickstart_run(tmp_path):
    """automation.md, `quickstart`: only a failed preflight keeps its output and ends the row: a probe that exits 0
    is followed by the install and the quickstart."""
    row = _row(tmp_path, {"preflight": (0, "device found\n", "", False), "shell": (1, "", "boom\n", False)},
               preflight=["probe"])
    assert (row["reason"], row["log_tail"]) == ("documented quickstart exited 1", "boom")


def test_a_timed_out_quickstart_is_inconclusive_with_what_it_printed_before_the_kill(tmp_path):
    """automation.md: "an execution timeout leaves an inconclusive record"; it keeps the output printed before the kill."""
    row = _row(tmp_path, {"shell": (process.TIMEOUT_RC, "downloading model\n", "50%\r75%\r", True)})
    assert row == {"action": 1, "item": ITEM, "location": "quickstart.md", "status": "INCONCLUSIVE",
                   "reason": "environment failed during documented quickstart", "log_tail": "downloading model\n50%\n75%"}


def test_an_environment_error_in_the_install_is_inconclusive_with_its_output(tmp_path):
    """automation.md: "Unavailable evidence ... leaves an inconclusive record"; the install's output stays on the row."""
    row = _row(tmp_path, {"shell": (1, "Collecting example\n", "Could not resolve host: pypi.example.invalid\n", False)},
               started=False)
    assert row == {"action": 1, "item": ITEM, "location": "quickstart.md", "status": "INCONCLUSIVE",
                   "reason": "environment failed during documented install",
                   "log_tail": "Collecting example\nCould not resolve host: pypi.example.invalid"}


@pytest.mark.parametrize(("stdout", "kept"), [("installed\n", {"log_tail": "installed"}), ("", {})])
def test_an_install_that_ends_before_the_quickstart_keeps_its_output(tmp_path, stdout, kept):
    """automation.md, `quickstart`: "the install" is one of the runs whose row keeps `log_tail`, here an install
    that exited 0 without reaching the quickstart."""
    row = _row(tmp_path, {"shell": (0, stdout, "", False)}, started=False)
    assert row == {"action": 1, "item": ITEM, "location": "quickstart.md", "status": "FAIL",
                   "reason": "install ended before the documented quickstart ran", **kept}


def test_a_failed_preflight_and_a_failed_environment_keep_their_output(tmp_path):
    """automation.md, `quickstart`: "the preflight, the creation of the Python environment" keep `log_tail` too; the
    probe and the venv keep their time limits of 30 and 120 seconds."""
    timeouts = {}
    probe = _row(tmp_path, {"preflight": (1, "", "level_zero: no device found\n", False)}, timeouts=timeouts,
                 preflight=["probe"])
    assert (probe["status"], probe["reason"], probe["log_tail"]) == (
        "INCONCLUSIVE", "required release hardware or environment is unavailable", "level_zero: no device found")
    assert timeouts == {"venv": 120, "preflight": 30}
    venv = _row(tmp_path, {"venv": (1, "", "Error: Command '{cwd}/venv/bin/python' returned 1\n", False)})
    assert (venv["status"], venv["reason"], venv["log_tail"]) == (
        "INCONCLUSIVE", "could not create clean Python environment", f"Error: Command '{WORKSPACE}/venv/bin/python' returned 1")


RETIREMENT = {"package": "example", "module": "example", "final_version": "1.0", "successor": "example.next",
              "docs": "index.html", "scope": "module"}


@pytest.mark.parametrize(("step", "reason"), [("pip", "final release install exited 1"),
                                               ("import", "import of final release exited 1")])
def test_a_failed_final_release_install_or_import_keeps_its_output(tmp_path, step, reason):
    """automation.md, `retirements`: "A failed install or import of the final release keeps its `log_tail`"."""
    outputs = {step: (1, f"{step} ran in {{cwd}}\n", "ModuleNotFoundError: example\n", False)}
    spec = {"product": "example", "profile": "Linux CPU", "retirements": [RETIREMENT]}
    [row] = check_items(spec, tmp_path, 2, "example import warning", runner=_fake(outputs))
    assert row == {"action": 2, "item": "example import warning", "status": "FAIL", "reason": reason,
                   "log_tail": f"{step} ran in {WORKSPACE}\nModuleNotFoundError: example"}


def test_an_import_with_no_warning_naming_the_successor_keeps_its_output(tmp_path):
    """automation.md, `retirements`: an import whose warnings do not name the successor keeps its `log_tail`."""
    warning = "x.py:1: DeprecationWarning: example is old\n"
    outputs = {"import": (0, "", warning, False)}
    spec = {"product": "example", "profile": "Linux CPU", "retirements": [RETIREMENT]}
    [row] = check_items(spec, tmp_path, 2, "example import warning", runner=_fake(outputs))
    assert row == {"action": 2, "item": "example import warning", "status": "FAIL",
                   "reason": "final release import emitted no warning naming the successor",
                   "log_tail": "x.py:1: DeprecationWarning: example is old"}


def test_the_tail_keeps_the_last_15_lines_each_bounded_with_credentials_redacted(tmp_path):
    """automation.md, `quickstart`: "the last 15 lines ..., each line cut at 500 characters, with URL credentials
    replaced by `***`"."""
    lines = [f"line {n}" for n in range(1, 21)]
    lines[-2] = "x" * 501
    lines[-1] = "pip download https://user:token@packages.example.invalid/simple/example/"
    row = _row(tmp_path, {"shell": (1, "\n".join(lines), "", False)})
    assert row["log_tail"].split("\n") == [*lines[5:18], "x" * 500 + LINE_CUT,
                                           "pip download https://***@packages.example.invalid/simple/example/"]


def test_the_workspace_path_reads_the_same_as_given_and_resolved(tmp_path):
    """automation.md, `quickstart`: the workspace path "as given and resolved" reads `<workspace>`, the longer first."""
    given = str(tmp_path / "w")
    resolved = str(tmp_path / "private") + given
    text = f"{resolved}/home/.cache\n{given}/venv/bin/python\n"
    assert log_tail(text, workspaces=(given, resolved, "")) == f"{WORKSPACE}/home/.cache\n{WORKSPACE}/venv/bin/python"


@pytest.mark.parametrize(("line", "kept"), [("y" * 500, "y" * 500), ("y" * 501, "y" * 500 + LINE_CUT)])
def test_eval_install_cuts_a_line_over_the_bound(tmp_path, line, kept):
    """docs/start/automation.md, `quickstart`: `eval install` keeps its `log_tail` through the same helper, so a line
    over 500 characters is cut there too."""
    def run(argv, **kwargs):
        return process.Completed(tuple(map(str, argv)), 1, stderr_bytes=f"{line}\nexit\n".encode())

    row = golden_check(Path("python"), {"run": "import example", "success": "ok"}, tmp_path, runner=run)
    assert (row["status"], row["log_tail"]) == ("FAIL", f"{kept}\nexit")


def test_eval_install_keeps_a_network_error_of_the_golden_path_inconclusive_with_its_output(tmp_path):
    """docs/start/automation.md, `quickstart`: `eval install` keeps `log_tail` through the same helper, here for a golden
    path that fails on a network error; stderr starts its own line after stdout that has no final newline."""
    def run(argv, **kwargs):
        return process.Completed(tuple(map(str, argv)), 1, b"fetching", b"Could not resolve host: pypi.example.invalid\n")

    row = golden_check(Path("python"), {"run": "import example", "success": "ok"}, tmp_path, runner=run)
    assert row == {"status": "INCONCLUSIVE", "reason": "golden path hit a network or disk error",
                   "log_tail": "fetching\nCould not resolve host: pypi.example.invalid"}


def test_the_success_pattern_matches_the_streams_as_written_and_the_tail_keeps_them_apart(tmp_path):
    """tests/test_eval_install_golden.py: ``success`` is a regular expression over stdout then stderr as written, so a
    pattern that spans the end of stdout still matches; only the kept tail starts stderr on its own line."""
    def run(argv, **kwargs):
        return process.Completed(tuple(map(str, argv)), 0, b"sum 6", b" device cpu")

    passing = golden_check(Path("python"), {"run": "import example", "success": "sum 6 device cpu"}, tmp_path, runner=run)
    assert passing == {"status": "PASS"}
    failing = golden_check(Path("python"), {"run": "import example", "success": "never"}, tmp_path, runner=run)
    assert failing["log_tail"] == "sum 6\n device cpu"


def test_the_output_of_the_install_commands_keeps_a_line_boundary_between_them(monkeypatch):
    """docs/start/automation.md, `quickstart`: the output of the install step is kept by line: a command that ends its
    output without a newline does not share a line with the next one's."""
    monkeypatch.setattr("dokimi.scorecard.install.missing_tool", lambda spec: None)
    outputs = iter([(b"created", b""), (b"", b"ERROR: no matching distribution\n")])

    def run(argv, **kwargs):
        stdout, stderr = next(outputs)
        return process.Completed(tuple(map(str, argv)), 0 if stdout else 1, stdout, stderr)

    _, rc, log, _ = create({"kind": "pip"}, Path("env"), "python", ["example"], runner=run)
    assert (rc, log) == (1, "created\nERROR: no matching distribution\n")


@POSIX_SHELL
def test_findings_recheck_and_the_card_read_a_record_whose_rows_keep_output(tmp_path, monkeypatch):
    """automation.md: `log_tail` is one more field of a row; `scorecard findings`, `recheck` and `scorecard build` find
    the row by its action and item as before."""
    (tmp_path / "quickstart.md").write_text(QUICKSTART, encoding="utf-8")
    code, record = run_release_check(monkeypatch, tmp_path, SPEC, without_pip)
    assert code == 1 and _quickstart_row(record)["log_tail"] == KEPT
    context = tmp_path / "context.json"
    context.write_text(json.dumps({"product": "example", "profile": "Linux CPU"}), encoding="utf-8")
    out = tmp_path / "report"
    args = parse_args(["scorecard", "findings", str(context), "--release", str(tmp_path / "release-check.json"),
                       "--out-dir", str(out)])
    args.func(args)
    findings = load_artifact("findings", out / "findings.json")
    [finding] = [row for row in findings["findings"] if row["selector"].get("action") == 1]
    assert (finding["selector"]["item"], finding["severity"]) == (ITEM, "blocker")
    card = build(Inputs("example", "Linux CPU", release=Evidence(record, str(tmp_path / "release-check.json"))))
    assert card["actions"][0]["status"] == "FAIL"
    observations = {"product": "example", "profile": "Linux CPU", "component": None, "findings": []}
    monkeypatch.setattr("dokimi.scorecard.release.check_items", partial(check_items, runner=without_pip))
    assert verify_release_item(finding, observations, SPEC, tmp_path) == "FAIL"
    (tmp_path / "quickstart.md").write_text("```sh\necho installing\n```\n\n```sh\necho done\n```\n", encoding="utf-8")
    assert verify_release_item(finding, observations, SPEC, tmp_path) == "PASS"
