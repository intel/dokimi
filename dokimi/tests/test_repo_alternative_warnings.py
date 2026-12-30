# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2130, folded #2126 and #2127: a brace alternative of a guidance glob or an ``also_scan`` entry that matches no file is
a warning of ``eval check --schema-only``, ``repo reach`` (globs only) and ``repo scan``.

Contract: repo-evaluation-contract.md, section 2, "`eval check --schema-only` and `repo reach` give the same warnings".
The scan's own texts for ``guidance.globs`` are pinned in ``test_repo_scan_brace_alternatives.py``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

import dokimi.repos.reach as reach
from dokimi.repos.guidance_globs import glob_warnings
from repo_eval_fixture import cli_parser, git

GLOB = "{**/AGENTS.md,**/CLAUDE.md,**/GEMINI.md}"
MANY = "{" + ",".join(f"a{i}" for i in range(17)) + "}.md"  # 17 alternatives: past the cap
ALSO = "guidance/also_scan alternative matches no file: "


def _alternative(alt: str, glob: str = GLOB, where: str = "") -> str:
    return f"guidance glob alternative matches no file{where}: {alt} (of {glob}, which matches another file)"


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _repo(root: Path, files: dict[str, str], globs: list[str], also: list[str] | None = None, runs: bool = False) -> Path:
    """A tree with a manifest at ``ev/repo-eval.yaml``; ``runs``: one that declares tasks, whose bases can be read."""
    manifest = {"schema": "repo_manifest.v1", "id": "toy", "guidance": {"globs": globs, **({"also_scan": also} if also else {})},
                **({"eval_dir": "ev", "tasks": "ev/tasks", "entry_points": {"grade": "python3 {eval_dir}/g.py"}} if runs else {})}
    return _write(root, {"ev/repo-eval.yaml": yaml.safe_dump(manifest), **files})


def _run(capsys, *argv: str) -> tuple[int, str, str]:
    args = cli_parser().parse_args([*argv, "--manifest", "ev/repo-eval.yaml"])
    code = 0
    try:
        args.func(args)
    except SystemExit as stop:
        code = int(stop.code or 0)
    out = capsys.readouterr()
    return code, out.out, out.err


def _checked(capsys, source: str, *extra: str) -> tuple[int, list[str]]:
    code, out, _ = _run(capsys, "eval", "check", "--schema-only", source, "--json", *extra)
    return code, json.loads(out)["data"]["warnings"]


def _task(base: str) -> str:
    return json.dumps({"id": "t", "family": "fix", "base": base, "grader": "tests", "prompt": "Fix it."})


def _commit(root: Path) -> str:
    if not (root / ".git").exists():
        git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "c")
    return git(root, "rev-parse", "HEAD").strip()


def test_a_glob_that_matches_warns_for_its_empty_alternative_and_one_that_does_not_is_named_whole():
    assert glob_warnings(["{a,b}.md", "{c,d}.md"], ["a.md"]) == [
        _alternative("b.md", "{a,b}.md"), "guidance glob matches no file: {c,d}.md"]


@pytest.mark.parametrize("runs", [False, True], ids=["guidance only", "tasks and no git history"])
def test_eval_check_warns_for_each_empty_alternative_in_the_words_of_the_scan(tmp_path, capsys, runs):
    files = {"AGENTS.md": "x\n", **({"ev/tasks/t/task.json": _task("a" * 40)} if runs else {})}
    root = str(_repo(tmp_path, files, [GLOB, "docs/*.md"], runs=runs))
    want = [_alternative("**/CLAUDE.md"), _alternative("**/GEMINI.md"), "guidance glob matches no file: docs/*.md"]
    assert _checked(capsys, root) == (0, want)
    assert _checked(capsys, root, "--fail-on", "warn") == (1, want)
    scanned = json.loads(_run(capsys, "repo", "scan", root, "--json")[1])["data"]["warnings"]
    assert [w for w in scanned if "matches no file" in w] == want


def test_eval_check_warns_for_no_alternative_when_all_match_or_past_the_cap(tmp_path, capsys):
    files = {"AGENTS.md": "x\n", "sub/CLAUDE.md": "x\n", "GEMINI.md": "x\n", "a0.md": "x\n"}
    assert _checked(capsys, str(_repo(tmp_path, files, [GLOB, MANY], [MANY]))) == (0, [])


def test_with_task_bases_an_alternative_is_reported_only_when_no_base_has_it(tmp_path, capsys):
    root = _repo(tmp_path, {"AGENTS.md": "x\n", "CLAUDE.md": "x\n", "docs/old.md": "x\n"}, [GLOB, "docs/{old,new}.md", "{p,q}.md"], runs=True)
    base = _commit(root)
    (root / "CLAUDE.md").unlink()  # the base has it, the eval tree lacks it
    (root / "docs/old.md").unlink()  # its glob matches at the base only
    _write(root, {"ev/tasks/t/task.json": _task(base), "ev/tasks/t/AGENTS.md": "x\n"})
    _commit(root)
    where = " at the eval tree or at any task base"
    code, warnings = _checked(capsys, f"{root}@HEAD")
    assert code == 0 and [w for w in warnings if "matches no file" in w] == [
        f"guidance glob matches no file{where}: {{p,q}}.md",
        _alternative("**/GEMINI.md", where=where), _alternative("docs/new.md", "docs/{old,new}.md", where)]


def test_a_file_a_base_has_only_in_eval_dir_does_not_count_for_an_alternative(tmp_path, capsys):
    root = _repo(tmp_path, {"AGENTS.md": "x\n", "ev/tasks/t/CLAUDE.md": "x\n"}, ["{**/AGENTS.md,**/CLAUDE.md}"], runs=True)
    base = _commit(root)
    (root / "ev/tasks/t/CLAUDE.md").unlink()
    _write(root, {"ev/tasks/t/task.json": _task(base)})
    _commit(root)
    assert any("**/CLAUDE.md (of" in w for w in _checked(capsys, f"{root}@HEAD")[1])


def _reach(tmp_path: Path, capsys, *extra: str) -> tuple[int, str, str]:
    profile = tmp_path / "fake.yaml"
    profile.write_text(yaml.safe_dump({
        "schema": "harness_profile.v1", "name": "fake", "bin": sys.executable, "version_cmd": ["{bin}", "--version"],
        "invoke": ["{bin}", "-p", "{prompt}", "--model", "{model}", "{tools}"], "tools": {"none": ["--tools", ""], "read": ["--tools", "Read"]},
        "config_dir_env": "FAKE_CONFIG_DIR", "env_allow": ["PATH"], "trace": "claude-stream-json",
        "guidance": {"names": ["CLAUDE.md"]}}), encoding="utf-8")
    (tmp_path / "work").mkdir(exist_ok=True)
    return _run(capsys, "repo", "reach", str(tmp_path / "r"), "--harness", str(profile), "--model", "m", "--work-dir", str(tmp_path / "work"), *extra)


def test_a_reach_dry_run_prints_the_glob_warnings_on_stderr_and_the_plan_on_stdout(tmp_path, capsys):
    _repo(tmp_path / "r", {"AGENTS.md": "x\n"}, ["**/AGENTS.md"], ["AGENTS.{md,rst}"])
    plain = _reach(tmp_path, capsys, "--dry-run")
    assert plain[0] == 0 and "warning:" not in plain[2]
    _repo(tmp_path / "r", {}, [GLOB, "docs/*.md"])
    code, out, err = _reach(tmp_path, capsys, "--dry-run")
    assert (code, json.loads(out)["files"]) == (0, ["AGENTS.md"])
    assert err.splitlines() == [f"warning: {w}" for w in (
        _alternative("**/CLAUDE.md"), _alternative("**/GEMINI.md"), "guidance glob matches no file: docs/*.md")]


def test_a_reach_run_prints_the_glob_warnings_once(tmp_path, capsys, monkeypatch):
    payload = {"scenarios": [], "summary": {"cost_usd": 0.0, "by_class": {}, "matrix": {}}, "files": []}
    monkeypatch.setattr(reach, "run_reach", lambda **_kwargs: payload)
    monkeypatch.setattr(reach, "save_reach", lambda _payload, out_dir: Path(out_dir) / "reach.json")
    monkeypatch.setattr(reach, "format_matrix", lambda _payload: "MATRIX")
    _repo(tmp_path / "r", {"AGENTS.md": "x\n"}, ["{**/AGENTS.md,**/CLAUDE.md}"])
    code, out, err = _reach(tmp_path, capsys, "--out-dir", str(tmp_path / "o"), "--json")
    assert code == 0 and "warnings" not in json.loads(out)["data"]
    assert [line for line in err.splitlines() if "warning" in line] == [f"warning: {_alternative('**/CLAUDE.md', '{**/AGENTS.md,**/CLAUDE.md}')}"]


def test_an_empty_also_scan_alternative_is_a_warning_that_changes_no_verdict(tmp_path, capsys):
    entry = "{CONTRIBUTING,HACKING,STYLE}.md"
    files = {"AGENTS.md": "x\n", "CONTRIBUTING.md": "`a.py`\n", "a.py": ""}
    want = [f"{ALSO}{alt} (of {entry}, which matches another file)" for alt in ("HACKING.md", "STYLE.md")]
    root = str(_repo(tmp_path / "r", files, ["AGENTS.md"], [entry]))
    code, out, _ = _run(capsys, "repo", "scan", root, "--json", "--fail-on", "fail")
    doc = json.loads(out)
    assert code == 0 and doc["data"]["warnings"] == want
    assert (doc["data"]["incomplete"], doc["data"]["incomplete_reasons"], doc["data"]["also_scan_files"]) == (False, [], ["CONTRIBUTING.md"])
    found = [f for s in doc["subjects"] for f in s["findings"] if f["code"] == "scan-warning"]
    assert [(f["message"], f["file"]) for f in found] == [(w, "ev/repo-eval.yaml") for w in want]
    assert _checked(capsys, root) == (0, want)
    plain = json.loads(_run(capsys, "repo", "scan", str(_repo(tmp_path / "p", files, ["AGENTS.md"], ["CONTRIBUTING.md"])), "--json")[1])["data"]
    assert plain["warnings"] == [] and plain["counts"] == doc["data"]["counts"]


def test_an_also_scan_entry_that_matches_nothing_keeps_its_one_reason_and_stays_incomplete(tmp_path, capsys):
    root = str(_repo(tmp_path, {"AGENTS.md": "x\n"}, ["AGENTS.md"], ["{HACKING,STYLE}.md"]))
    code, out, _ = _run(capsys, "repo", "scan", root, "--json", "--fail-on", "fail")
    data = json.loads(out)["data"]
    assert code == 1 and data["warnings"] == data["incomplete_reasons"] == ["guidance/also_scan matches no file: {HACKING,STYLE}.md"]


def test_a_brace_of_also_scan_whose_alternatives_all_match_warns_for_none(tmp_path, capsys):
    root = str(_repo(tmp_path, {"AGENTS.md": "x\n", "A.md": "x\n", "B.md": "x\n"}, ["AGENTS.md"], ["{A,B}.md", MANY.replace("a0", "A")]))
    assert json.loads(_run(capsys, "repo", "scan", root, "--json")[1])["data"]["warnings"] == []
