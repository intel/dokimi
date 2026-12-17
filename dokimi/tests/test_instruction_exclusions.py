# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1931: ``guidance.instructions: all`` leaves out a ``CLAUDE.local.md`` below a skills directory: the ``?*.md`` globs
of the skills rules match it, a glob has no negation, so the rule names it in ``excluded_names``
(docs/repo-evaluation-contract.md §2)."""

from __future__ import annotations

from pathlib import Path

import pytest

from dokimi.pattern_glob import match_posix_glob
from dokimi.repos import WorkTree, check_repo, parse_manifest
from dokimi.repos import guidance_history
from dokimi.repos.instruction_rules import RULES, instruction_exclusions, instruction_globs
from dokimi.repos.l0 import guidance_files
from dokimi.repos.guidance_globs import GuidanceGlobs, glob_selects, matches_guidance

SKILL_DIRS = [".claude/skills", ".codex/skills", ".agents/skills"]
LOCAL = "CLAUDE.local.md"


def _manifest(guidance: dict):
    return parse_manifest({"schema": "repo_manifest.v1", "id": "x", "guidance": guidance})


def _all():
    return _manifest({"instructions": "all"})


def test_the_three_skill_reference_globs_exclude_the_local_private_name_and_no_other_glob_does():
    skill_globs = {f"{d}/**/?*.md" for d in SKILL_DIRS}
    assert instruction_exclusions() == {g: frozenset({LOCAL}) for g in skill_globs}
    assert skill_globs <= set(instruction_globs())


@pytest.mark.parametrize("directory", SKILL_DIRS)
def test_a_glob_matches_the_local_private_file_that_its_rule_does_not(directory):
    path = f"{directory}/s/{LOCAL}"
    assert any(match_posix_glob(g, path) for g in instruction_globs())
    assert not any(rule.match(path) and not rule.local_private for rule in RULES)
    assert [r for r in RULES if r.match(path)] == [r for r in RULES if r.match(path) and r.local_private]


@pytest.mark.parametrize("directory", SKILL_DIRS)
def test_instructions_all_does_not_select_a_claude_local_md_below_a_skills_directory(directory):
    globs = _all().guidance_globs
    for path in (f"{directory}/s/{LOCAL}", f"{directory}/{LOCAL}", f"{directory}/g/s/references/{LOCAL}"):
        assert not matches_guidance(globs, path), path
    for path in (f"{directory}/s/ref.md", f"{directory}/s/SKILL.md", f"{directory}/s/references/CLAUDE.md"):
        assert matches_guidance(globs, path), path


def test_the_name_is_left_out_only_of_the_skills_globs():
    globs = _all().guidance_globs
    assert not matches_guidance(globs, LOCAL) and not matches_guidance(globs, f"src/{LOCAL}")
    assert matches_guidance(globs, ".claude/skills/s/local.md") and matches_guidance(globs, ".claude/skills/s/x" + LOCAL)


@pytest.mark.parametrize("declared", [".claude/skills/**", ".claude/skills/**/?*.md", f".claude/skills/s/{LOCAL}"])
def test_a_path_a_declared_glob_names_stays_selected(declared):
    manifest = _manifest({"instructions": "all", "globs": [declared]})
    assert matches_guidance(manifest.guidance_globs, f".claude/skills/s/{LOCAL}")
    assert not matches_guidance(manifest.guidance_globs, f".codex/skills/s/{LOCAL}")


def test_a_manifest_without_instructions_all_excludes_nothing():
    manifest = _manifest({"globs": [".claude/skills/**/?*.md"]})
    assert matches_guidance(manifest.guidance_globs, f".claude/skills/s/{LOCAL}")
    assert matches_guidance(tuple(_all().guidance_globs), f".claude/skills/s/{LOCAL}")  # a plain tuple excludes nothing


def test_globs_built_without_exclusions_exclude_nothing():
    globs = GuidanceGlobs(["a/*.md"])
    assert globs.excluded == {} and globs.exclusion_key() == ()
    assert glob_selects(globs, "a/*.md", f"a/{LOCAL}") and matches_guidance(globs, "a/x.md")


def test_one_glob_of_the_expansion_selects_by_its_own_exclusion():
    manifest = _all()
    assert not glob_selects(manifest.guidance_globs, ".claude/skills/**/?*.md", f".claude/skills/s/{LOCAL}")
    assert glob_selects(manifest.guidance_globs, ".claude/skills/**/?*.md", ".claude/skills/s/a.md")


def _tree(tmp_path: Path) -> WorkTree:
    for rel in ("AGENTS.md", ".claude/skills/s/SKILL.md", ".claude/skills/s/ref.md", f".claude/skills/s/{LOCAL}",
                f".codex/skills/s/{LOCAL}", f".agents/skills/s/{LOCAL}", ".agents/skills/s/ref.md", LOCAL):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x\n", encoding="utf-8")
    return WorkTree(tmp_path)


def test_the_scan_and_the_manifest_check_list_no_local_private_file_of_a_skill(tmp_path):
    tree, manifest = _tree(tmp_path), _all()
    expected = [".agents/skills/s/ref.md", ".claude/skills/s/SKILL.md", ".claude/skills/s/ref.md", "AGENTS.md"]
    assert sorted(guidance_files(tree, manifest)) == expected
    assert sorted(check_repo(tree, manifest).guidance_files) == expected


def test_a_file_the_scan_is_told_to_read_by_path_stays_in_the_list(tmp_path):
    tree = _tree(tmp_path)
    assert f".claude/skills/s/{LOCAL}" in guidance_files(tree, _all(), (f".claude/skills/s/{LOCAL}",))


def test_the_guidance_history_does_not_share_a_cache_entry_between_globs_that_select_differently(monkeypatch):
    keys: list[tuple] = []

    def record(*key):
        keys.append(key)
        return ()

    monkeypatch.setattr(guidance_history, "_read_guidance_commits", record)
    expanded = _all().guidance_globs
    for globs in (expanded, tuple(expanded)):
        guidance_history._guidance_commits(Path("g"), "abc", globs, ".eval", ())
    assert keys[0][:2] == keys[1][:2] and keys[0] != keys[1]
    assert GuidanceGlobs.from_key(keys[0][2], keys[0][5]).excluded == expanded.excluded
