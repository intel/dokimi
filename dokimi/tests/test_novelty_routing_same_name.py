# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""File identity and visible-card rules for same-name competitors."""

from __future__ import annotations

import json
import os

import pytest

from dokimi.cli import build_parser
from dokimi.novelty.client import LLMClient
from dokimi.novelty.routing import (
    Candidate, RoutingInputError, check_field, lexical_routing, load_candidate, model_routing,
)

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
    copy = Candidate(name="linux-perf", description="inspect Linux process and kernel performance",
                     path="/b/linux-perf/SKILL.md")
    check_field(gold, [TBB, copy])
    with pytest.raises(RoutingInputError, match="against itself"):
        check_field(gold, [TBB, gold])


def test_a_competitor_with_the_same_visible_card_is_refused():
    gold = Candidate("linux-perf", "profile a binary", path="/a/linux-perf/SKILL.md")
    copy = Candidate("linux-perf", "profile a binary", path="/b/linux-perf/SKILL.md")
    with pytest.raises(RoutingInputError, match="identical routing card"):
        check_field(gold, [TBB, copy])


def test_competitors_with_the_same_visible_card_are_refused():
    first = Candidate("csv", "Read a CSV file", path="/a/csv/SKILL.md")
    second = Candidate("csv", "Read a CSV file", path="/b/csv/SKILL.md")
    with pytest.raises(RoutingInputError, match="identical routing card"):
        check_field(TBB, [first, second])
    check_field(TBB, [first, Candidate("csv", "Write a CSV file", path=second.path)])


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


def test_hard_links_cannot_route_against_the_same_file_or_list_it_twice(tmp_path):
    ref = _copy_of(tmp_path / "first" / "a", "profile a binary with perf")
    alias = tmp_path / "second" / "a"
    alias.mkdir(parents=True)
    try:
        (alias / "SKILL.md").hardlink_to(tmp_path / "first" / "a" / "SKILL.md")
    except OSError as error:
        pytest.skip(f"hard links unavailable: {error}")
    first, _, _ = load_candidate(ref)
    second, _, _ = load_candidate(f"skill:{alias}")
    assert first.path != second.path
    with pytest.raises(RoutingInputError, match="against itself"):
        check_field(first, [second])
    with pytest.raises(RoutingInputError, match="more than once"):
        check_field(TBB, [first, second])


def test_file_identity_ignores_the_display_name(tmp_path):
    path = str(tmp_path / "a" / "SKILL.md")
    gold = Candidate("gold", "profile a binary", path=path)
    alias = Candidate("other-name", "profile a binary", path=path)
    with pytest.raises(RoutingInputError, match="against itself"):
        check_field(gold, [alias])
    with pytest.raises(RoutingInputError, match="more than once"):
        check_field(TBB, [gold, alias])


def test_no_pick_rows_record_null_paths():
    lexical = lexical_routing([TBB], ["the and of"])["per_query"][0]
    assert lexical["rank"] is None
    assert lexical["picked_path"] is None
    client = LLMClient(model="m", role="selector", transport=lambda _p, _s: ('{"pick": 0}', None))
    model = model_routing([TBB], ["q"], client=client)["per_query"][0]
    assert model["picked"] is None and model["abstained"]
    assert model["picked_path"] is None


def test_repeat_agreement_distinguishes_two_picks_with_the_same_name():
    candidates = [Candidate("a", "profile a binary", path="/first/a/SKILL.md"),
                  Candidate("a", "sample Linux stack traces", path="/second/a/SKILL.md")]
    replies = iter(['{"pick": 1}', '{"pick": 2}'])
    client = LLMClient(model="m", role="selector", transport=lambda _p, _s: (next(replies), None))
    result = model_routing(candidates, ["q"], client=client, repeats=2)
    assert {row["picked_path"] for row in result["per_query"]} == {c.path for c in candidates}
    noise = result["noise"]
    assert noise["per_query"][0]["picks"] == ["a", "a"]
    assert noise["per_query"][0]["modal_pick"] == "a"
    picks_by_repeat = [row["picked_path"] for row in result["per_query"]]
    assert noise["per_query"][0]["picked_paths"] == picks_by_repeat
    assert noise["per_query"][0]["modal_pick_path"] == picks_by_repeat[0]
    assert noise["mean_agreement"] == 0.5
    assert noise["unstable_queries"] == 1
