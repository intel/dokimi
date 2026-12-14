# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1739: ``guidance.instructions: all`` and the globs it expands to (docs/repo-evaluation-contract.md §2).

The globs of :data:`dokimi.repos.instruction_rules.RULES` and the rules' own predicates describe one set of files.
"""

from __future__ import annotations

import pytest

from dokimi.pattern_glob import match_posix_glob
from dokimi.repos import ManifestError, parse_manifest
from dokimi.repos.instruction_rules import RULES, instruction_globs

MATCHED = [
    "AGENTS.md", "src/AGENTS.md", "a/b/AGENTS.md", "AGENTS.override.md", "pkg/AGENTS.override.md",
    "CLAUDE.md", ".claude/CLAUDE.md", "src/CLAUDE.md", "a/.claude/CLAUDE.md",
    ".claude/rules/a.md", ".claude/rules/x/y.md", ".claude/skills/s/SKILL.md", ".claude/skills/SKILL.md",
    ".github/copilot-instructions.md", ".github/instructions/py.instructions.md",
    ".github/instructions/python/tests.instructions.md", ".github/agents/a.agent.md",
    ".cursor/rules/a.mdc", ".cursor/rules/.mdc", ".cursor/rules/x/y.mdc", "lib/.cursor/rules/a.mdc", ".cursorrules",
    "lib/.cursor/rules/sub/.mdc", "lib/.cursor/rules/sub/x/.mdc", "lib/.cursor/rules/sub/a.mdc",
    "GEMINI.md", "a/GEMINI.md", ".windsurf/rules/a.md", ".windsurfrules",
    ".codex/skills/b/SKILL.md", ".agents/skills/a/SKILL.md", ".agents/skills/g/a/SKILL.md", ".agents/skills/SKILL.md",
    ".claude/skills/s/other.md", ".claude/skills/s/references/api.md", ".claude/skills/README.md", ".claude/skills/xSKILL.md",
    ".agents/skills/a/reference.md", ".agents/skills/g/a/references/x.md", ".codex/skills/b/notes.md",
    ".clinerules", ".clinerules/a.md", ".clinerules/x/a.txt",
    ".roo/rules/a.md", ".roo/rules/a/b.txt", ".roo/rules-code/a.md", ".roo/rules-code/x/y.txt",
    ".roo/rules-code/x/.md", ".roorules", ".roorules-code", ".roorules-code.md", ".roomodes",
]
NOT_MATCHED = [
    "CLAUDE.local.md", "src/CLAUDE.local.md", "docs/CLAUDE.md.bak", "CLAUDE.md/x", "AGENTS.md.orig", "README.md",
    ".claude/rules/a.txt", ".claude/skills/s/run.sh", ".claude/skills/s/.md",
    ".agents/skills/a/data.json", ".codex/skills/b/notes.txt", ".agents/other/reference.md",
    ".github/instructions/x.md", ".github/instructions.md", ".github/agents/a.md", "docs/.github/copilot-instructions.md",
    ".cursor/rules/a.md", "lib/.cursor/rules/.mdc", "cursor/rules/a.mdc",
    ".agents/other/SKILL.md", ".codex/SKILL.md", "docs/.agents/skills/a/SKILL.md", ".agents/skills/a/xSKILL.md.bak",
    ".windsurf/rules/a.txt", ".clinerules/a.yaml", ".roo/rules-code/a.json", ".roo/rules-code/.md",
    ".roo/rules-/a.md", ".roorules-", "src/main.py",
]


def _by_rules(path: str) -> bool:
    return any(rule.match(path) and not rule.local_private for rule in RULES)


def _by_globs(path: str) -> bool:
    return any(match_posix_glob(g, path) for g in instruction_globs())


@pytest.mark.parametrize("path", MATCHED + NOT_MATCHED)
def test_the_globs_match_a_path_exactly_when_a_rule_does(path):
    """What keeps ``RULES`` and its globs in step: a rule added without its globs, or a glob that drifts from its
    rule's predicate, makes a path of the corpus differ."""
    assert _by_globs(path) == _by_rules(path) == (path in MATCHED)


@pytest.mark.parametrize("path", MATCHED)
def test_each_rule_has_globs_for_every_path_its_predicate_matches(path):
    """A glob dropped from one rule is not noticed through another rule's wider glob (``?*.md`` also matches a SKILL.md)."""
    for rule in RULES:
        if rule.match(path) and not rule.local_private:
            assert any(match_posix_glob(g, path) for g in rule.globs), (path, rule.globs)


def test_every_rule_but_a_local_private_one_has_globs():
    """A rule added to ``RULES`` without ``globs`` would leave its files out of ``instructions: all``."""
    assert [r for r in RULES if not r.local_private and not r.globs] == []
    assert [r for r in RULES if r.local_private and r.globs] == []


def test_the_globs_have_no_brace_and_no_repeat():
    globs = instruction_globs()
    assert len(set(globs)) == len(globs)
    assert not any("{" in g for g in globs)  # the 16-alternative cap of contract §2 is for braces


def _raw(guidance: dict) -> dict:
    return {"schema": "repo_manifest.v1", "id": "x", "guidance": guidance}


def test_instructions_all_alone_expands_to_the_instruction_globs():
    manifest = parse_manifest(_raw({"instructions": "all"}))
    assert manifest.guidance_globs == instruction_globs()
    assert manifest.written_globs == ()


def test_instructions_all_with_globs_keeps_the_declared_ones_first_and_once():
    declared = ["docs/*.md", "GEMINI.md"]
    manifest = parse_manifest(_raw({"instructions": "all", "globs": declared}))
    assert manifest.guidance_globs[:2] == tuple(declared)
    assert manifest.guidance_globs.count("GEMINI.md") == 1
    assert set(manifest.guidance_globs) == set(declared) | set(instruction_globs())
    assert manifest.written_globs == tuple(declared)


@pytest.mark.parametrize("guidance", [
    {"instructions": "all"},
    {"instructions": "all", "also_scan": ["CONTRIBUTING.md"]},
    {"instructions": "all", "globs": ["docs/*.md", "GEMINI.md"], "also_scan": ["README.md"]},
    {"globs": ["**/AGENTS.md"]},
])
def test_the_manifest_written_back_parses_to_an_equal_manifest(guidance):
    manifest = parse_manifest(_raw(guidance))
    written = manifest.to_dict()["guidance"]
    assert ("instructions" in written) == ("instructions" in guidance)
    assert parse_manifest(_raw(written)) == manifest


@pytest.mark.parametrize("guidance", [
    {},
    {"also_scan": ["CONTRIBUTING.md"]},
    {"instructions": "none"},
    {"instructions": True},
    {"globs": []},
    {"instructions": "all", "extra": 1},
])
def test_a_guidance_with_neither_globs_nor_all_instructions_is_refused(guidance):
    with pytest.raises(ManifestError):
        parse_manifest(_raw(guidance))
