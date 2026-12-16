# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1962: ``scripts/mutate_changed.py --gate-paths FILE`` fails the run on an unwaived survivor under the paths of FILE.

The issue's "What" items cited below: (1) the path option, (2) the paths kept in the repository, (3) the job
passes the option (tests/test_mutation_comment_workflow.py), (4) nothing else changes: a ``mutation-ok``
waives one operator at one line, and an ``inconclusive`` survivor fails nothing. The rules of the paths
file (package-relative entries, a directory matches by path component, every entry names something that
exists, a file with no entry is refused) are this PR's description.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

from tests.mutation_run_helpers import load_script, mutation_run

mc = load_script("mutate_changed_gate")
mg = importlib.import_module("mutate_gate")

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
REAL_PACKAGE = Path(__file__).resolve().parents[1] / "dokimi"
SRC = "def b(x):\n    return x == 2\n"
TESTS = "from dokimi.zz import b\n\n\ndef test_b_is_only_called():\n    b(2)\n"
COVER = {2: ["tests/test_zz.py::test_b_is_only_called"]}
IN, OUT = ["zz.py\n"], ["__init__.py\n"]  # the toy package holds these two files: the survivors are in zz.py


def _paths(tmp_path: Path, lines: list[str], name: str = "paths.txt") -> str:
    path = tmp_path / name
    path.write_text("".join(lines), encoding="utf-8")
    return str(path)


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *flags: str, src: str = SRC, **kw: tuple[str, ...]) -> tuple[int, dict]:
    return mutation_run(mc, tmp_path, monkeypatch, src, TESTS, COVER, *flags, **kw)


# ---- the paths file ------------------------------------------------------------------------------------------------


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    pkg = tmp_path / "proj" / "dokimi"
    for rel in ("eval/x.py", "eval/sub/y.py", "gate/g.py", "evaluation.py", "eval_x/y.py", "exit_codes.py"):
        (pkg / rel).parent.mkdir(parents=True, exist_ok=True)
        (pkg / rel).write_text("", encoding="utf-8")
    monkeypatch.setattr(mc, "PROJECT", tmp_path / "proj")
    return pkg


def _refused(tmp_path: Path, capsys: pytest.CaptureFixture[str], target: str, *more: str) -> str:
    """The usage error of ``main`` for the paths file ``target``: exit code 2, and the text it printed."""
    with pytest.raises(SystemExit) as stop:
        mc.main(["--base", "HEAD", "--gate-paths", target, *more])
    assert stop.value.code == 2
    return capsys.readouterr().err


@pytest.mark.parametrize("content", [b"", b"# only a comment\n# and another\n", b"\n  \n\t\n", b"   \n# c\n\n"])
def test_a_file_with_no_entry_is_refused_since_it_would_gate_nothing(tmp_path, package, capsys, content):
    target = tmp_path / "p.txt"
    target.write_bytes(content)
    assert f"{target}: names no path, so it would gate nothing" in _refused(tmp_path, capsys, str(target))


def test_a_missing_file_a_directory_and_a_file_that_is_not_utf8_are_refused(tmp_path, package, capsys):
    assert f"{tmp_path / 'none.txt'}: is not a readable file" in _refused(tmp_path, capsys, str(tmp_path / "none.txt"))
    assert f"{tmp_path}: is not a readable file" in _refused(tmp_path, capsys, str(tmp_path))
    bad = tmp_path / "bad.txt"
    bad.write_bytes(b"eval/\n\xff\xfe\n")
    assert f"{bad}: is not UTF-8" in _refused(tmp_path, capsys, str(bad))


@pytest.mark.parametrize(("entry", "why"), [
    ("nosuch/", "is not a directory of the package"),
    ("nosuch.py", "names no file or directory of the package"),
    ("exit_codes.py/", "is not a directory of the package"),
    ("/etc/passwd", "is an absolute path"),
    ("/eval/", "is an absolute path"),
    ("../scripts/", "has a '..' component"),
    ("eval/../gate/", "has a '..' component"),
    ("..", "has a '..' component"),
    (".", "is not a plain relative path"),
    ("eval//", "is not a plain relative path"),
    ("eval/./sub", "is not a plain relative path"),
    ("eval/nosuch.py", "names no file or directory of the package"),
])
def test_an_entry_that_names_nothing_of_the_package_is_refused_with_its_line_and_text(tmp_path, package, capsys, entry, why):
    target = _paths(tmp_path, ["# c\n", "eval/\n", "\n", f"{entry}\n", "gate/\n"])
    assert f"{target}: line 4: {entry!r} {why}" in _refused(tmp_path, capsys, target)


@pytest.mark.parametrize(("entry", "why"), [
    ("eval\\sub", "has a backslash; write the path with '/'"),
    ("eval\\sub\\", "has a backslash; write the path with '/'"),
    ("eval\\..\\gate", "has a backslash; write the path with '/'"),
    ("C:/x.py", "is an absolute path"),
    ("C:\\x.py", "is an absolute path"),
    ("C:x.py", "is an absolute path"),
])
def test_a_windows_separator_or_drive_is_refused_even_when_such_a_name_exists(tmp_path, package, capsys, entry, why):
    """A native ``\\`` or ``C:`` would reach ``package / name`` on Windows, but the matcher compares Git's ``/`` paths."""
    for rel in ("eval\\sub/y.py", "C:/x.py", "C:x.py"):
        (package / rel).parent.mkdir(parents=True, exist_ok=True)
        (package / rel).write_text("", encoding="utf-8")
    target = _paths(tmp_path, [f"{entry}\n"])
    assert f"{target}: line 1: {entry!r} {why}" in _refused(tmp_path, capsys, target)


def test_an_entry_with_or_without_its_slash_a_blank_line_and_a_trailing_space_are_one_list(tmp_path, package):
    lines = ["# the paths\n", "eval/  \n", "\n", "  gate\n", "exit_codes.py \n", "eval/sub\n"]
    assert mg.load_paths(_paths(tmp_path, lines), package) == ["eval/", "gate/", "exit_codes.py", "eval/sub/"]
    assert mg.load_paths(_paths(tmp_path, ["eval\n", "gate/\n"], "b.txt"), package) == ["eval/", "gate/"]


def test_a_directory_entry_matches_by_path_component_and_a_file_entry_only_that_file():
    gate = {"mode": "scoped", "paths_file": "p", "paths": ["eval/", "exit_codes.py", "eval/sub/"]}
    gated = ["eval/x.py", "eval/sub/y.py", "eval/a/b/c.py", "exit_codes.py"]
    ungated = ["evaluation.py", "eval_x/y.py", "exit_codes.pyc", "sub/exit_codes.py", "sub/eval/x.py", "eval", "gate/g.py"]
    assert [p for p in gated if not mg.is_gated(gate, f"dokimi/dokimi/{p}")] == []
    assert [p for p in ungated if mg.is_gated(gate, f"dokimi/dokimi/{p}")] == []
    assert not mg.is_gated(gate, "scripts/eval/x.py") and not mg.is_gated(gate, "dokimi/eval/x.py")
    assert mg.is_gated({"mode": "all", "paths_file": None, "paths": None}, "scripts/eval/x.py")
    assert not mg.is_gated(None, "dokimi/dokimi/eval/x.py")


def test_the_real_paths_file_parses_and_each_entry_names_a_file_or_directory_of_the_package():
    """#1962 item 2: a rename of one of the modules fails here, not as a usage error in CI."""
    found = mg.load_paths(str(SCRIPTS / "mutation_gate_paths.txt"), REAL_PACKAGE)
    assert found == ["eval/", "gate/", "metrics/", "report/", "scorecard/", "harnesses/", "exit_codes.py"]
    assert [(REAL_PACKAGE / p.rstrip("/")).is_dir() for p in found] == [True] * 6 + [False]
    assert [(REAL_PACKAGE / p).is_file() for p in found[-1:]] == [True]


def test_the_real_paths_file_starts_with_the_license_header_and_the_parser_skips_it():
    """CI's license header step (skywalking-eyes) reads this file; its comment lines must not become entries."""
    lines = (SCRIPTS / "mutation_gate_paths.txt").read_text(encoding="utf-8").splitlines()
    assert lines[:2] == ["# Copyright (C) 2026 Intel Corporation", "# SPDX-License-Identifier: Apache-2.0"]
    assert not any(p.startswith(("#", "Copyright", "SPDX")) for p in mg.load_paths(str(SCRIPTS / "mutation_gate_paths.txt"), REAL_PACKAGE))


# ---- the gate ------------------------------------------------------------------------------------------------------


def test_a_survivor_in_a_gated_path_fails_the_run_and_one_elsewhere_is_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """#1962 item 1: the path option fails on an unwaived survivor under its paths, and reports one elsewhere as before."""
    rc, report = _run(tmp_path, monkeypatch, "--gate-paths", _paths(tmp_path, IN))
    out = capsys.readouterr().out
    assert rc == 1 and len(report["survivors"]) == 3 and all(s["gated"] is True for s in report["survivors"])
    assert out.count("::error file=dokimi/dokimi/zz.py,line=2::mutant survived") == 3 and "::warning file" not in out
    rc, report = _run(tmp_path, monkeypatch, "--gate-paths", _paths(tmp_path, OUT, "out.txt"))
    out = capsys.readouterr().out
    assert rc == 0 and len(report["survivors"]) == 3 and all(s["gated"] is False for s in report["survivors"])
    assert out.count("::warning file=dokimi/dokimi/zz.py,line=2::mutant survived") == 3 and "::error" not in out


def test_fail_on_survivor_alone_gates_every_path_and_with_a_paths_file_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """#1962 item 1: ``--fail-on-survivor`` keeps its meaning; given with a file that excludes the survivor, every path is gated."""
    rc, report = _run(tmp_path, monkeypatch, "--fail-on-survivor")
    assert rc == 1 and all(s["gated"] is True for s in report["survivors"])
    assert capsys.readouterr().out.count("::error file=dokimi/dokimi/zz.py,line=2::mutant survived") == 3
    rc, report = _run(tmp_path, monkeypatch, "--fail-on-survivor", "--gate-paths", _paths(tmp_path, OUT))
    assert rc == 1 and all(s["gated"] is True for s in report["survivors"]) and "::warning file" not in capsys.readouterr().out
    assert _refused(tmp_path, capsys, str(tmp_path / "gone.txt"), "--fail-on-survivor").endswith("is not a readable file\n")


def test_a_waived_survivor_in_a_gated_path_fails_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1962 item 4: ``# mutation-ok[<operator>]: <reason>`` waives one operator at one line."""
    src = "def b(x):\n    return x == 2  # mutation-ok[flip-compare,bump-int,return-none]: equivalent here\n"
    rc, report = _run(tmp_path, monkeypatch, "--gate-paths", _paths(tmp_path, IN), src=src)
    assert rc == 0 and {m["status"] for m in report["mutants"]} == {"waived"} and report["survivors"] == []
    one = "def b(x):\n    return x == 2  # mutation-ok[flip-compare]: equivalent here\n"
    rc, report = _run(tmp_path / "one", monkeypatch, "--gate-paths", _paths(tmp_path, IN), src=one)
    assert rc == 1 and sorted(m["status"] for m in report["mutants"]) == ["survived", "survived", "waived"]


@pytest.mark.parametrize("comment", ["# mutation-ok: equivalent here", "# mutation-ok[flip-compare,bump-int,return-none]:", "# mutation-ok[typo]: why"])
def test_a_waiver_with_no_operator_no_reason_or_an_unknown_operator_waives_nothing_so_the_run_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, comment: str
) -> None:
    src = f"def b(x):\n    return x == 2  {comment}\n"
    rc, report = _run(tmp_path, monkeypatch, "--gate-paths", _paths(tmp_path, IN), src=src)
    assert rc == 1 and len(report["survivors"]) == 3 and report["waived"] == []


def test_an_inconclusive_survivor_in_a_gated_path_fails_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1962 item 4: a survivor whose candidate test file did not run is ``inconclusive``."""
    rc, report = _run(tmp_path, monkeypatch, "--gate-paths", _paths(tmp_path, IN), skipped=("tests/test_late.py",))
    assert rc == 0 and {m["status"] for m in report["mutants"]} == {"inconclusive"} and report["survivors"] == []


# ---- the report ----------------------------------------------------------------------------------------------------


def test_the_comment_result_and_the_summary_say_which_survivors_are_gated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    comment, summary = tmp_path / "comment.json", tmp_path / "summary.md"
    flags = ("--comment-json", str(comment), "--markdown", str(summary))
    _, report = _run(tmp_path, monkeypatch, *flags)
    result = json.loads(comment.read_text(encoding="utf-8"))
    assert result["gate"] is None and [s["gated"] for s in result["survivors"]] == [False] * 3
    assert report["gate"] is None
    plain = summary.read_text(encoding="utf-8")
    assert "Gated" not in plain and "fail the job" not in plain and "| Tests run |\n|---|---|---|---|---:|\n" in plain

    paths = _paths(tmp_path, ["# c\n", "zz.py\n", "__init__.py\n"])
    _run(tmp_path, monkeypatch, "--gate-paths", paths, *flags)
    result = json.loads(comment.read_text(encoding="utf-8"))
    assert result["gate"] == {"mode": "scoped", "paths_file": paths[:mc.CELL]} and [s["gated"] for s in result["survivors"]] == [True] * 3
    text = summary.read_text(encoding="utf-8")
    assert f"Unwaived survivors under these paths fail the job (`{paths}`): `zz.py`, `__init__.py`\n" in text
    assert "| Tests run | Gated |\n|---|---|---|---|---:|---|\n" in text and text.count("| 1 | yes |") == 3

    _run(tmp_path, monkeypatch, "--gate-paths", _paths(tmp_path, OUT, "o.txt"), *flags)
    assert [s["gated"] for s in json.loads(comment.read_text(encoding="utf-8"))["survivors"]] == [False] * 3
    assert summary.read_text(encoding="utf-8").count("| 1 | no |") == 3

    _run(tmp_path, monkeypatch, "--fail-on-survivor", *flags)
    assert json.loads(comment.read_text(encoding="utf-8"))["gate"] == {"mode": "all"}
    assert "Unwaived survivors under these paths" not in summary.read_text(encoding="utf-8")
    _run(tmp_path, monkeypatch, "--fail-on-survivor", "--gate-paths", paths, *flags)
    assert json.loads(comment.read_text(encoding="utf-8"))["gate"] == {"mode": "all", "paths_file": paths[:mc.CELL]}
