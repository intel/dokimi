# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A `skill routing` rerun with no usable queries keeps the finished result at --out (#687 D-4)."""

from __future__ import annotations

import json

import pytest

from dokimi.cli import build_parser
from dokimi.files import InputError


def _skill(tmp_path, name, description, body="# B\n\n## Profile a binary with perf\n"):
    root = tmp_path / name
    root.mkdir()
    (root / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\n{body}", encoding="utf-8")
    return f"skill:{root}"


def _route(tmp_path, out, queries):
    path = tmp_path / "queries.json"
    path.write_text(json.dumps(queries), encoding="utf-8")
    gold = tmp_path / "perf"
    skill = f"skill:{gold}" if gold.exists() else _skill(tmp_path, "perf", "profile a binary with perf record")
    other = f"skill:{tmp_path / 'tbb'}" if (tmp_path / "tbb").exists() else _skill(
        tmp_path, "tbb", "parallelize loops with task groups")
    args = build_parser().parse_args(["skill", "routing", skill, "--competitors", other,
                                      "--queries", str(path), "--out", str(out)])
    args.func(args)


def test_a_rerun_with_no_usable_query_keeps_the_finished_result(tmp_path):
    out = tmp_path / "routing.json"
    _route(tmp_path, out, ["profile a binary with perf"])
    finished = out.read_text(encoding="utf-8")
    assert json.loads(finished)["lexical"]["n_queries_scored"] == 1

    with pytest.raises(InputError) as refused:
        _route(tmp_path, out, ["the a of"])  # no content word: nothing to score

    assert out.read_text(encoding="utf-8") == finished
    message = str(refused.value)
    assert message.startswith("no usable queries: ")
    assert f"Kept the earlier routing result in {out}" in message


@pytest.mark.parametrize("earlier", [None, "no_queries"])
def test_the_record_is_written_where_no_result_is(tmp_path, earlier):
    out = tmp_path / "routing.json"
    if earlier is not None:
        out.write_text(json.dumps({"status": earlier, "reason": "an earlier run"}), encoding="utf-8")

    with pytest.raises(InputError) as refused:
        _route(tmp_path, out, ["the a of"])

    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["status"] == "no_queries" and record["reason"] != "an earlier run"
    assert str(refused.value).endswith(f"Wrote {out} with status no_queries")


@pytest.mark.parametrize("earlier", [{"mode": "all_vs_all", "n_candidates": 2, "result": {"lexical": {}}},
                                     {"artifact": "skill:x", "status": "partial", "n_candidates": 2}],
                         ids=["all-vs-all", "partial"])
def test_an_all_vs_all_or_partial_result_is_kept_too(tmp_path, earlier):
    out = tmp_path / "routing.json"
    out.write_text(json.dumps(earlier), encoding="utf-8")

    with pytest.raises(InputError):
        _route(tmp_path, out, ["the a of"])

    assert json.loads(out.read_text(encoding="utf-8")) == earlier
