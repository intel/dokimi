# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1745: a brace in `guidance.globs` still selects what any alternative selects, and `repo scan` warns for each
alternative that matches no file while the glob matches one (docs/repo-evaluation-contract.md §2)."""

from __future__ import annotations

import json
from pathlib import Path

from repo_eval_fixture import cli_parser, git

from dokimi.artifacts import schema_errors

MANIFEST = ".github/dokimi/repo.yaml"
PREFIX = "guidance glob alternative matches no file: "


def _repo(root: Path, glob: str, files: dict[str, str]) -> Path:
    manifest = f"schema: repo_manifest.v1\nid: r\nguidance: {{globs: [{json.dumps(glob)}]}}\n"
    for rel, text in {MANIFEST: manifest, **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _run(root: Path, capsys, *extra: str) -> tuple[dict, int]:
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest", MANIFEST, "--json", *extra])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return json.loads(capsys.readouterr().out), code


def _scan(root: Path, capsys, *extra: str) -> tuple[dict, int]:
    doc, code = _run(root, capsys, *extra)
    return doc["data"], code


def _no_file(data: dict) -> list[str]:
    return [w for w in data["warnings"] if "matches no file" in w]


def _alternative(alt: str, glob: str) -> str:
    return f"{PREFIX}{alt} (of {glob}, which matches another file)"


AGENTS = {"AGENTS.md": "Run `src/main.py`.\n", "src/main.py": ""}


def test_a_brace_alternative_with_no_file_is_a_warning_while_the_other_one_is_read(tmp_path, capsys):
    glob = "{**/AGENTS.md,**/CLAUDE.md}"
    data, code = _scan(_repo(tmp_path / "r", glob, AGENTS), capsys)
    assert data["files"] == ["AGENTS.md"]
    assert data["warnings"] == [_alternative("**/CLAUDE.md", glob)]
    assert schema_errors("repo_readiness.v1", {"schema_version": "repo_readiness.v1", **data}) == []
    assert code == 0


def test_the_warning_is_a_finding_at_the_manifest(tmp_path, capsys):
    glob = "{**/AGENTS.md,**/CLAUDE.md}"
    doc, _ = _run(_repo(tmp_path / "r", glob, AGENTS), capsys)
    findings = [f for s in doc["subjects"] for f in s["findings"] if f["code"] == "scan-warning"]
    assert [(f["message"], f["file"]) for f in findings] == [(_alternative("**/CLAUDE.md", glob), MANIFEST)]


def test_the_warning_changes_no_status_count_or_exit_code(tmp_path, capsys):
    plain, plain_code = _scan(_repo(tmp_path / "plain", "**/AGENTS.md", AGENTS), capsys, "--fail-on", "fail")
    braced, braced_code = _scan(_repo(tmp_path / "braced", "{**/AGENTS.md,**/CLAUDE.md}", AGENTS), capsys,
                                "--fail-on", "fail")
    assert plain["warnings"] == [] and len(braced["warnings"]) == 1
    for key in ("counts", "files", "incomplete", "claims"):
        assert braced[key] == plain[key], key
    assert braced_code == plain_code == 0


def test_a_brace_whose_alternatives_all_match_warns_for_none(tmp_path, capsys):
    files = {**AGENTS, "CLAUDE.md": "Run `src/main.py`.\n"}
    data, _ = _scan(_repo(tmp_path / "r", "{**/AGENTS.md,**/CLAUDE.md}", files), capsys)
    assert data["warnings"] == []


def test_a_brace_where_no_alternative_matches_keeps_the_one_warning_for_the_glob(tmp_path, capsys):
    glob = "{**/CLAUDE.md,**/GEMINI.md}"
    data, _ = _scan(_repo(tmp_path / "r", glob, AGENTS), capsys)
    assert _no_file(data) == [f"guidance glob matches no file: {glob}"]
    assert "no guidance file to scan" in data["warnings"]


def test_each_alternative_that_matches_nothing_has_its_own_warning(tmp_path, capsys):
    glob = "{AGENTS,CLAUDE,GEMINI}.md"
    data, _ = _scan(_repo(tmp_path / "r", glob, AGENTS), capsys)
    assert data["warnings"] == [_alternative("CLAUDE.md", glob), _alternative("GEMINI.md", glob)]


def test_a_wildcard_alternative_that_matches_nothing_is_warned_about_like_a_literal_one(tmp_path, capsys):
    glob = ".github/workflows/*.{yml,yaml}"
    files = {**AGENTS, ".github/workflows/ci.yml": "name: ci\n"}
    data, _ = _scan(_repo(tmp_path / "r", glob, files), capsys)
    assert data["files"] == [".github/workflows/ci.yml"]
    assert _no_file(data) == [_alternative(".github/workflows/*.yaml", glob)]


def test_an_alternative_of_a_nested_brace_is_named_with_its_whole_spelling(tmp_path, capsys):
    glob = "{docs,src}/{a,b}.md"
    data, _ = _scan(_repo(tmp_path / "r", glob, {"docs/a.md": "x\n"}), capsys)
    assert data["warnings"] == [_alternative(alt, glob) for alt in ("docs/b.md", "src/a.md", "src/b.md")]


def test_a_gitignored_alternative_is_warned_about_as_one_the_tree_lacks(tmp_path, capsys):
    glob = "{**/AGENTS.md,**/CLAUDE.md}"
    root = _repo(tmp_path / "r", glob, {**AGENTS, "CLAUDE.md": "x\n", ".gitignore": "CLAUDE.md\n"})
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    assert "CLAUDE.md" not in git(root, "ls-files")
    data, _ = _scan(root, capsys)
    assert data["files"] == ["AGENTS.md"]
    assert data["warnings"] == [_alternative("**/CLAUDE.md", glob)]


def test_a_brace_past_the_alternative_cap_gives_no_alternative_warning(tmp_path, capsys):
    glob = "{" + ",".join(f"a{i}" for i in range(17)) + "}.md"  # 17 alternatives: the brace is read as `*`
    data, _ = _scan(_repo(tmp_path / "r", glob, {"a0.md": "x\n"}), capsys)
    assert data["files"] == ["a0.md"] and data["warnings"] == []
