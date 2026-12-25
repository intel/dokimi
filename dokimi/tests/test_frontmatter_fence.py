# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""An indented ``---`` is YAML content, not the fence that closes the frontmatter (#2335).

Every reader of a ``SKILL.md`` block has to find the same closing line as ``parse_frontmatter``.
"""

import importlib.util
from pathlib import Path

import pytest

from dokimi.external.content_checks import _front_matter_source
from dokimi.external.finding_lines import key_line
from dokimi.external.skillopt import _candidate_text
from dokimi.frontmatter import parse_frontmatter, parse_frontmatter_strict
from dokimi.novelty.artifact import load_artifact_text
from dokimi.novelty.spans import _frontmatter_end
from dokimi.repos.arms import _frontmatter_name
from dokimi.skills.formats import _frontmatter
from dokimi.skills.loader import load_skill

BLOCK = "---\ndescription: |-\n  one\n  ---\n  two\nname: example\n---\n"
TEXT = BLOCK + "Body\n"


@pytest.fixture
def skill_md(tmp_path) -> Path:
    path = tmp_path / "example" / "SKILL.md"
    path.parent.mkdir()
    path.write_text(TEXT, encoding="utf-8")
    return path


@pytest.mark.parametrize("parse", [parse_frontmatter, parse_frontmatter_strict])
@pytest.mark.parametrize(("style", "description"), [("|-", "one\n---\ntwo"), (">-", "one --- two")])
@pytest.mark.parametrize("indent", [" ", "  ", "      "])
def test_an_indented_rule_stays_in_the_description(parse, style, description, indent):
    text = f"---\ndescription: {style}\n{indent}one\n{indent}---\n{indent}two\nname: example\n---\nBody"

    assert parse(text) == ({"description": description, "name": "example"}, "Body")


@pytest.mark.parametrize("parse", [parse_frontmatter, parse_frontmatter_strict])
@pytest.mark.parametrize("fence", ["---", "---  ", "---\t", "---\r"])
def test_a_fence_with_trailing_whitespace_still_closes_the_block(parse, fence):
    assert parse(f"---\nname: example\n{fence}\nBody") == ({"name": "example"}, "Body")


def test_an_indented_fence_alone_leaves_the_block_unclosed(tmp_path):
    text = "---\nname: example\n  ---\nBody"
    (tmp_path / "SKILL.md").write_text(text, encoding="utf-8")

    assert parse_frontmatter(text) == ({}, text)
    with pytest.raises(ValueError, match="no closing '---' line"):
        load_skill(tmp_path)


def test_a_skill_loads_with_its_whole_description(skill_md):
    skill = load_skill(skill_md.parent)

    assert (skill.name, skill.description, skill.body.strip()) == ("example", "one\n---\ntwo", "Body")


def test_the_other_readers_of_the_block_find_the_same_end(skill_md):
    assert load_artifact_text(f"skill:{skill_md}")[3] == BLOCK.rstrip("\n")
    assert _frontmatter_end(TEXT.splitlines()) == 6
    assert _frontmatter_name(skill_md) == "example"
    assert key_line(TEXT, "name") == 6
    assert _front_matter_source(TEXT).endswith("name: example")
    assert _candidate_text(TEXT, "Body", "New body") == BLOCK + "New body\n"


def test_the_flat_fallback_reads_past_an_indented_rule():
    # `**/*` is an alias to YAML, so the block is read as flat `key: value` lines.
    assert _frontmatter("---\ndescription: a\n  ---\nglobs: **/*\n---\nBody")["globs"] == "**/*"


def test_the_profile_sync_copies_the_whole_block():
    script = Path(__file__).resolve().parents[1] / "scripts" / "sync_skilltext_profile.py"
    spec = importlib.util.spec_from_file_location("sync_skilltext_profile", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.frontmatter_block(TEXT) == BLOCK
