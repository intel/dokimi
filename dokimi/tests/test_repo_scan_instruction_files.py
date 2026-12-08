# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1739: `repo scan` names the instruction files the guidance misses, `guidance.instructions: all` reads them all,
and the default reads what `repo inspect` lists (docs/repo-evaluation-contract.md §2 and §8)."""

from __future__ import annotations

import json
from pathlib import Path

from dokimi.artifacts import schema_errors
from dokimi.cli import build_parser
from dokimi.repos import WorkTree
from dokimi.repos.manifest import check_repo, load_manifest

TREE = {
    "src/main.py": "",
    "AGENTS.md": "The entry point is `src/main.py`.\n",
    "CLAUDE.md": "Run `src/gone_claude.py` first.\n",
    "GEMINI.md": "Run `src/gone_gemini.py` first.\n",
    ".github/instructions/python/tests.instructions.md": "---\napplyTo: '**/*.py'\n---\nTests: `src/gone_tests.py`.\n",
    ".cursor/rules/style.mdc": "---\nalwaysApply: true\n---\nFollow `src/gone_style.py`.\n",
    ".claude/skills/build/SKILL.md": "---\nname: build\ndescription: Build\n---\nRun `src/gone_build.py`.\n",
    "CLAUDE.local.md": "Mine: `src/gone_local.py`.\n",
}
UNSCANNED = [
    ".claude/skills/build/SKILL.md (claude-code)",
    ".cursor/rules/style.mdc (cursor)",
    ".github/instructions/python/tests.instructions.md (github-copilot)",
    "CLAUDE.md (claude-code, github-copilot)",
    "GEMINI.md (gemini, github-copilot)",
]
HINT = "; add it to guidance.globs or set guidance.instructions: all"
FAILED = {
    (".claude/skills/build/SKILL.md", "src/gone_build.py"), (".cursor/rules/style.mdc", "src/gone_style.py"),
    (".github/instructions/python/tests.instructions.md", "src/gone_tests.py"),
    ("CLAUDE.md", "src/gone_claude.py"), ("GEMINI.md", "src/gone_gemini.py"),
}


def _repo(tmp_path: Path, guidance: str | None, files: dict[str, str] = TREE) -> Path:
    root = tmp_path / "repo"
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    if guidance is not None:
        manifest = root / ".github" / "dokimi" / "repo.yaml"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(f"schema: repo_manifest.v1\nid: r\nguidance: {guidance}\n", encoding="utf-8")
    return root


def _scan(capsys, root: Path, *extra: str) -> tuple[dict, int]:
    argv = ["repo", "scan", str(root), "--json", *extra]
    if (root / ".github/dokimi/repo.yaml").exists():
        argv += ["--manifest", ".github/dokimi/repo.yaml"]
    args = build_parser().parse_args(argv)
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    captured = capsys.readouterr()
    return json.loads(captured.out)["data"], code


def _fails(payload: dict) -> set[tuple[str, str]]:
    return {(c["file"], c["claim"]) for c in payload["claims"] if c["status"] == "fail"}


def test_each_unscanned_instruction_file_is_a_warning_and_nothing_else(tmp_path, capsys):
    """contract §8: the warning changes no count and is no `incomplete` reason, so `--fail-on fail` exits as before."""
    payload, code = _scan(capsys, _repo(tmp_path, '{globs: ["**/AGENTS.md"]}'), "--fail-on", "fail")
    assert payload["files"] == ["AGENTS.md"]
    assert payload["warnings"] == [f"instruction file not scanned: {p}{HINT}" for p in UNSCANNED]
    assert payload["counts"]["fail"] == 0 and payload["counts"]["total"] == 1
    assert payload["incomplete"] is False and payload["incomplete_reasons"] == []
    assert code == 0


def test_the_warnings_validate_against_the_readiness_schema(tmp_path, capsys):
    payload, _ = _scan(capsys, _repo(tmp_path, '{globs: ["**/AGENTS.md"]}'))
    assert schema_errors("repo_readiness.v1", {"schema_version": "repo_readiness.v1", **payload}) == []


def test_the_text_report_lists_the_warning_and_still_passes_the_gate(tmp_path, capsys):
    root = _repo(tmp_path, '{globs: ["**/AGENTS.md"]}')
    args = build_parser().parse_args(["repo", "scan", str(root), "--manifest", ".github/dokimi/repo.yaml",
                                      "--fail-on", "fail"])
    args.func(args)
    out = capsys.readouterr().out
    assert f"  warning: instruction file not scanned: GEMINI.md (gemini, github-copilot){HINT}" in out


def test_a_file_named_by_globs_or_also_scan_is_no_warning(tmp_path, capsys):
    root = _repo(tmp_path, '{globs: ["**/AGENTS.md", "**/GEMINI.md"], also_scan: ["CLAUDE.md"]}')
    payload, _ = _scan(capsys, root)
    assert payload["files"] == ["AGENTS.md", "CLAUDE.md", "GEMINI.md"]
    assert payload["warnings"] == [f"instruction file not scanned: {p}{HINT}" for p in UNSCANNED[:3]]


def test_a_local_private_file_is_not_listed(tmp_path, capsys):
    root = _repo(tmp_path, '{globs: ["**/AGENTS.md"]}', {"AGENTS.md": "x\n", "CLAUDE.local.md": "y\n"})
    payload, _ = _scan(capsys, root)
    assert payload["warnings"] == []


def test_a_link_to_a_scanned_file_is_no_warning_but_a_link_to_an_unscanned_one_is(tmp_path, capsys):
    """contract §8: `CLAUDE.md -> AGENTS.md` was checked as `AGENTS.md`; `GEMINI.md -> notes.md` was checked as nothing."""
    root = _repo(tmp_path, '{globs: ["**/AGENTS.md"]}', {"AGENTS.md": "x\n", "notes.md": "y\n"})
    (root / "CLAUDE.md").symlink_to("AGENTS.md")
    (root / "GEMINI.md").symlink_to("notes.md")
    payload, _ = _scan(capsys, root)
    assert payload["warnings"] == [f"instruction file not scanned: GEMINI.md (gemini, github-copilot){HINT}"]


def test_instructions_all_reads_every_instruction_file_without_a_missing_kind_warning(tmp_path, capsys):
    payload, code = _scan(capsys, _repo(tmp_path, "{instructions: all}"), "--fail-on", "fail")
    assert payload["files"] == [".claude/skills/build/SKILL.md", ".cursor/rules/style.mdc",
                                ".github/instructions/python/tests.instructions.md", "AGENTS.md", "CLAUDE.md", "GEMINI.md"]
    assert _fails(payload) == FAILED
    assert payload["warnings"] == []  # no .windsurf, .roo, ... in the tree, and no warning for them
    assert code == 1  # the failed claims, not a missing file


def test_instructions_all_with_globs_reads_both_and_warns_only_for_a_glob_it_wrote(tmp_path, capsys):
    root = _repo(tmp_path, '{instructions: all, globs: ["docs/*.md", "nowhere/*.md"]}',
                 {**TREE, "docs/guide.md": "Run `src/gone_guide.py`.\n"})
    payload, _ = _scan(capsys, root)
    assert "docs/guide.md" in payload["files"] and "GEMINI.md" in payload["files"]
    assert _fails(payload) == FAILED | {("docs/guide.md", "src/gone_guide.py")}
    assert payload["warnings"] == ["guidance glob matches no file: nowhere/*.md"]


def test_instructions_all_in_a_tree_with_no_instruction_file_is_an_incomplete_scan(tmp_path, capsys):
    payload, code = _scan(capsys, _repo(tmp_path, "{instructions: all}", {"src/main.py": ""}), "--fail-on", "fail")
    assert payload["files"] == []
    assert payload["incomplete_reasons"] == ["no guidance file to scan"]
    assert code == 1


def test_a_scan_without_a_manifest_reads_every_instruction_file_repo_inspect_lists(tmp_path, capsys):
    root = _repo(tmp_path, None)
    args = build_parser().parse_args(["repo", "scan", str(root), "--json"])
    args.func(args)
    captured = capsys.readouterr()
    payload = json.loads(captured.out)["data"]
    assert _fails(payload) == FAILED | {("CLAUDE.local.md", "src/gone_local.py")}  # CLAUDE.local.md is loaded, as before
    assert {"AGENTS.md", *(f for f, _ in FAILED)} <= set(payload["files"])
    assert payload["warnings"] == []
    assert "every instruction file repo inspect lists" in captured.err
    assert "**/AGENTS.md" not in captured.err


def test_eval_check_warns_for_a_written_glob_that_matches_nothing_but_not_for_an_expanded_one(tmp_path):
    """contract §2: the expanded globs give no "matches no file" warning for a kind the tree lacks."""
    root = _repo(tmp_path, '{instructions: all, globs: ["nowhere/*.md"]}')
    report = check_repo(WorkTree(root), load_manifest(WorkTree(root), ".github/dokimi/repo.yaml"))
    assert sorted(report.guidance_files) == [".claude/skills/build/SKILL.md", ".cursor/rules/style.mdc",
                                             ".github/instructions/python/tests.instructions.md", "AGENTS.md",
                                             "CLAUDE.md", "GEMINI.md"]
    assert [w for w in report.warnings if "matches no file" in w] == ["guidance glob matches no file: nowhere/*.md"]


def test_a_manifest_file_with_instructions_all_is_read(tmp_path, capsys):
    root = _repo(tmp_path, None)
    manifest = tmp_path / "m.yaml"
    manifest.write_text("schema: repo_manifest.v1\nid: r\nguidance: {instructions: all}\n", encoding="utf-8")
    args = build_parser().parse_args(["repo", "scan", str(root), "--json", "--manifest-file", str(manifest)])
    args.func(args)
    assert _fails(json.loads(capsys.readouterr().out)["data"]) == FAILED
