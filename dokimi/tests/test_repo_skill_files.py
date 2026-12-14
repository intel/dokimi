# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1859: the Codex project skills (`.agents/skills`, `.codex/skills`) are instruction files like the Claude ones,
so `repo inspect` lists them and `guidance.instructions: all` scans them (docs/repo-evaluation-contract.md §2).
#1881: so are the other Markdown files of a skill, counted under their skill."""

from __future__ import annotations

import json
from pathlib import Path

from dokimi.cli import build_parser
from dokimi.repos.instruction_rules import detect_instructions

SKILLS = {".claude/skills/c": "c", ".agents/skills/a": "a", ".codex/skills/b": "b"}
MANIFEST = "schema: repo_manifest.v1\nid: r3\nguidance:\n  instructions: all\n"


def _skill_repo(tmp_path: Path) -> Path:
    root = tmp_path / "r"
    files = {"AGENTS.md": "- Sources are in `.github/`.\n", ".github/dokimi/repo.yaml": MANIFEST}
    for directory, name in SKILLS.items():
        files[f"{directory}/SKILL.md"] = (f"---\nname: {name}\ndescription: Probe skill {name}.\n---\n"
                                          f"Run `.github/gone_{name}.sh`.\n")
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _run(capsys, *argv: str) -> tuple[str, int]:
    args = build_parser().parse_args(list(argv))
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return capsys.readouterr().out, code


def test_repo_inspect_lists_the_skills_of_all_three_project_directories(tmp_path, capsys):
    root = _skill_repo(tmp_path)
    out, _ = _run(capsys, "repo", "inspect", str(root))
    assert ": 4 instruction files (1 root), " in out
    out, _ = _run(capsys, "repo", "inspect", str(root), "--json")
    listed = {i["path"]: (i["harnesses"], i["scope"], i["activation"], i["directory"])
              for i in json.loads(out)["data"]["instructions"]}
    assert {p: v for p, v in listed.items() if p != "AGENTS.md"} == {
        ".claude/skills/c/SKILL.md": (["claude-code"], "capability", "on-demand", ".claude/skills/c"),
        ".agents/skills/a/SKILL.md": (["codex"], "capability", "on-demand", ".agents/skills/a"),
        ".codex/skills/b/SKILL.md": (["codex"], "capability", "on-demand", ".codex/skills/b"),
    }


def test_instructions_all_scans_the_codex_skills_and_fails_their_stale_paths(tmp_path, capsys):
    root = _skill_repo(tmp_path)
    out, code = _run(capsys, "repo", "scan", str(root), "--manifest", ".github/dokimi/repo.yaml",
                     "--fail-on", "fail", "--json")
    data = json.loads(out)["data"]
    assert data["files"] == [".agents/skills/a/SKILL.md", ".claude/skills/c/SKILL.md", ".codex/skills/b/SKILL.md",
                             "AGENTS.md"]
    assert {(c["file"], c["claim"]) for c in data["claims"] if c["status"] == "fail"} == {
        (".agents/skills/a/SKILL.md", ".github/gone_a.sh"), (".claude/skills/c/SKILL.md", ".github/gone_c.sh"),
        (".codex/skills/b/SKILL.md", ".github/gone_b.sh")}
    assert data["warnings"] == [] and code == 1


def test_a_manifest_with_narrow_globs_is_warned_about_a_codex_skill_it_skips(tmp_path, capsys):
    root = _skill_repo(tmp_path)
    (root / ".github/dokimi/repo.yaml").write_text(
        "schema: repo_manifest.v1\nid: r3\nguidance:\n  globs: ['AGENTS.md']\n", encoding="utf-8")
    out, _ = _run(capsys, "repo", "scan", str(root), "--manifest", ".github/dokimi/repo.yaml", "--json")
    warned = [w.split(";")[0] for w in json.loads(out)["data"]["warnings"]]
    assert warned == ["instruction file not scanned: .agents/skills/a/SKILL.md (codex)",
                      "instruction file not scanned: .claude/skills/c/SKILL.md (claude-code)",
                      "instruction file not scanned: .codex/skills/b/SKILL.md (codex)"]


REFERENCES = {
    ".claude/skills/c/reference.md": "tools/c_gone.py",
    ".agents/skills/a/references/api.md": "tools/a_gone.py",
    ".codex/skills/b/reference.md": "tools/b_gone.py",
}


def _skill_repo_with_references(tmp_path: Path) -> Path:
    root = _skill_repo(tmp_path)
    (root / "tools").mkdir()
    (root / "tools/build.py").write_text("print('build')\n", encoding="utf-8")
    for rel, stale in REFERENCES.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(f"# Steps\n\nRun `python {stale}`.\n", encoding="utf-8")
    return root


def test_repo_inspect_counts_the_files_of_a_skill_under_it_and_lists_them_with_its_directory(tmp_path, capsys):
    root = _skill_repo_with_references(tmp_path)
    (root / ".claude/skills/README.md").write_text("# Skills\n", encoding="utf-8")  # in no skill: counted
    out, _ = _run(capsys, "repo", "inspect", str(root))
    assert ": 5 instruction files (1 root), plus 3 skill reference files, " in out
    out, _ = _run(capsys, "repo", "inspect", str(root), "--json")
    listed = {i["path"]: (i["harnesses"], i["scope"], i["activation"], i["directory"])
              for i in json.loads(out)["data"]["instructions"]}
    assert {p: listed[p] for p in REFERENCES} == {
        ".claude/skills/c/reference.md": (["claude-code"], "capability", "on-demand", ".claude/skills/c"),
        ".agents/skills/a/references/api.md": (["codex"], "capability", "on-demand", ".agents/skills/a"),
        ".codex/skills/b/reference.md": (["codex"], "capability", "on-demand", ".codex/skills/b"),
    }


def test_a_skill_file_is_grouped_under_the_closest_skill_and_a_loose_one_has_no_directory():
    paths = [".agents/skills/g/SKILL.md", ".agents/skills/g/a/SKILL.md", ".agents/skills/g/a/references/x.md",
             ".agents/skills/g/overview.md", ".claude/skills/README.md"]
    got = {i.path: i.directory for i in detect_instructions(paths)}
    assert got == {".agents/skills/g/SKILL.md": ".agents/skills/g", ".agents/skills/g/a/SKILL.md": ".agents/skills/g/a",
                   ".agents/skills/g/a/references/x.md": ".agents/skills/g/a",
                   ".agents/skills/g/overview.md": ".agents/skills/g", ".claude/skills/README.md": None}


def test_a_path_specific_file_in_a_skill_keeps_its_own_record_and_directory():
    paths = [".agents/skills/a/SKILL.md", ".agents/skills/a/references/AGENTS.md", ".claude/skills/c/SKILL.md",
             ".claude/skills/c/CLAUDE.md", ".agents/skills/z/GEMINI.md", ".codex/skills/b/AGENTS.override.md"]
    got = {(i.path, i.scope): i.directory for i in detect_instructions(paths)}
    assert got == {
        (".agents/skills/a/SKILL.md", "capability"): ".agents/skills/a",
        (".agents/skills/a/references/AGENTS.md", "path-specific"): ".agents/skills/a/references",
        (".agents/skills/a/references/AGENTS.md", "capability"): ".agents/skills/a",
        (".claude/skills/c/SKILL.md", "capability"): ".claude/skills/c",
        (".claude/skills/c/CLAUDE.md", "path-specific"): ".claude/skills/c",
        (".claude/skills/c/CLAUDE.md", "capability"): ".claude/skills/c",
        (".agents/skills/z/GEMINI.md", "path-specific"): ".agents/skills/z",
        (".agents/skills/z/GEMINI.md", "capability"): None,
        (".codex/skills/b/AGENTS.override.md", "path-specific"): ".codex/skills/b",
        (".codex/skills/b/AGENTS.override.md", "capability"): None,
    }


def test_a_skill_md_outside_the_skill_rules_does_not_make_a_skill_directory():
    got = {i.path: i.directory for i in detect_instructions([".agents/SKILL.md", ".agents/skills/ref.md"])}
    assert got == {".agents/skills/ref.md": None}


def test_the_summary_counts_a_path_specific_file_in_a_skill_once_and_its_reference_record_apart(tmp_path, capsys):
    root = _skill_repo(tmp_path)
    (root / ".agents/skills/a/references").mkdir()
    (root / ".agents/skills/a/references/AGENTS.md").write_text("# Ref\n", encoding="utf-8")
    out, _ = _run(capsys, "repo", "inspect", str(root))
    assert ": 5 instruction files (1 root), plus 1 skill reference file, " in out


def test_a_local_private_file_in_a_skill_is_no_skill_reference(tmp_path, capsys):
    paths = [".claude/skills/s/SKILL.md", ".claude/skills/s/CLAUDE.local.md", ".agents/skills/a/CLAUDE.local.md"]
    got = {(i.path, i.scope, i.local_private) for i in detect_instructions(paths)}
    assert got == {(".claude/skills/s/SKILL.md", "capability", False),
                   (".claude/skills/s/CLAUDE.local.md", "local-private", True),
                   (".agents/skills/a/CLAUDE.local.md", "local-private", True)}
    root = _skill_repo(tmp_path)
    (root / ".claude/skills/c/CLAUDE.local.md").write_text("# Mine\n", encoding="utf-8")
    out, _ = _run(capsys, "repo", "inspect", str(root))
    assert ": 5 instruction files (1 root), " in out and "skill reference" not in out


def test_instructions_all_reads_the_files_of_each_skill_and_fails_their_stale_paths(tmp_path, capsys):
    root = _skill_repo_with_references(tmp_path)
    out, code = _run(capsys, "repo", "scan", str(root), "--manifest", ".github/dokimi/repo.yaml",
                     "--fail-on", "fail", "--json")
    data = json.loads(out)["data"]
    assert set(REFERENCES) <= set(data["files"])
    failed = {(c["file"], c["claim"]) for c in data["claims"] if c["status"] == "fail"}
    assert {(f, c) for f, c in failed if f in REFERENCES} == set(REFERENCES.items())
    assert data["warnings"] == [] and code == 1


def test_a_manifest_with_narrow_globs_is_warned_about_a_skill_file_it_skips(tmp_path, capsys):
    root = _skill_repo_with_references(tmp_path)
    (root / ".github/dokimi/repo.yaml").write_text(
        "schema: repo_manifest.v1\nid: r3\nguidance:\n  globs: ['**/SKILL.md', 'AGENTS.md']\n", encoding="utf-8")
    out, _ = _run(capsys, "repo", "scan", str(root), "--manifest", ".github/dokimi/repo.yaml", "--json")
    warned = [w.split(";")[0] for w in json.loads(out)["data"]["warnings"]]
    assert warned == ["instruction file not scanned: .agents/skills/a/references/api.md (codex)",
                      "instruction file not scanned: .claude/skills/c/reference.md (claude-code)",
                      "instruction file not scanned: .codex/skills/b/reference.md (codex)"]
