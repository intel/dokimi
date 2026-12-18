# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Same-name competitors: a copy of the skill in another file is a competitor, the same file is not."""

from __future__ import annotations

import json
import os

import pytest

from dokimi.cli import build_parser
from dokimi.novelty.routing import Candidate, RoutingInputError, check_field

TBB = Candidate(name="onetbb-quickstart",
                description="Parallelize C++ loops with oneTBB task groups")


def _parse(*argv):
    return build_parser().parse_args(list(argv))


def _skill(tmp_path, name, description, body="# B\n\n## A section here\n"):
    root = tmp_path / name
    root.mkdir()
    (root / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\n{body}", encoding="utf-8")
    return f"skill:{root}"


def test_a_same_name_copy_in_another_file_is_a_competitor_and_the_same_file_is_not():
    gold = Candidate(name="linux-perf", description="profile a binary", path="/a/linux-perf/SKILL.md")
    copy = Candidate(name="linux-perf", description="profile a binary", path="/b/linux-perf/SKILL.md")
    check_field(gold, [TBB, copy])
    with pytest.raises(RoutingInputError, match="against itself"):
        check_field(gold, [TBB, gold])


def _copy_of(root, description):
    """A SKILL.md named ``a`` under ``root``: two of these are two copies of one skill name."""
    root.mkdir(parents=True)
    (root / "SKILL.md").write_text(f"---\nname: a\ndescription: {description}\n---\n\n# B\n\n## A\n",
                                   encoding="utf-8")
    return f"skill:{root}"


def test_a_routing_run_takes_a_same_name_copy_as_a_competitor(tmp_path):
    # A duplicate copy (same name, other file) is what a harness would list twice: one field member each.
    gold = _skill(tmp_path, "a", "profile a binary with perf")
    copy = _copy_of(tmp_path / "copy" / "a", "profile a binary with perf, a second copy")
    queries = tmp_path / "q.txt"
    queries.write_text("profile a binary\n", encoding="utf-8")
    out = tmp_path / "routing.json"
    args = _parse("skill", "routing", gold, "--competitors", copy, "--queries", str(queries),
                  "--out", str(out))
    args.func(args)
    lexical = json.loads(out.read_text(encoding="utf-8"))["lexical"]
    assert lexical["n_candidates"] == 2
    # The name is shared, so the row says which copy was picked by its path.
    paths = {os.path.realpath(tmp_path / "a" / "SKILL.md"),
             os.path.realpath(tmp_path / "copy" / "a" / "SKILL.md")}
    assert lexical["per_query"][0]["picked_path"] in paths


def test_a_catalog_pick_saves_the_skill_file_path(tmp_path):
    gold = _skill(tmp_path, "a", "profile a binary with perf")
    catalog = tmp_path / "catalog"
    catalog.mkdir()
    _skill(catalog, "db-tuner", "index a database query")
    queries = tmp_path / "queries.txt"
    queries.write_text("index a database query\n", encoding="utf-8")
    out = tmp_path / "routing.json"
    args = _parse("skill", "routing", gold, "--against", str(catalog),
                  "--queries", str(queries), "--out", str(out))
    args.func(args)
    row = json.loads(out.read_text(encoding="utf-8"))["lexical"]["per_query"][0]
    assert row["picked"] == "db-tuner"
    assert row["picked_path"] == os.path.realpath(catalog / "db-tuner" / "SKILL.md")
