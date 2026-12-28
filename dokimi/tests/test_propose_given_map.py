# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2394: `eval tasks propose` exits 2 on a given --map that is not there (docs/quickstart.md, "Exit codes", row 2)."""

from __future__ import annotations

import json
import os

import pytest

from dokimi.cli import build_parser
from dokimi.llm import FakeAdapter, use_adapter
from tests.cli_refusal import refusal


@pytest.fixture
def graph(tmp_path):
    path = tmp_path / "graph.json"
    path.write_text(json.dumps({"artifact_name": "g", "nodes": [{"id": "n1", "text": "a", "path_class": "core"}]}),
                    encoding="utf-8")
    return path


def _run(*argv):
    args = build_parser().parse_args(list(argv))
    with refusal() as outcome:
        args.func(args)
    return outcome


def _propose(tmp_path, graph, evals, *options):
    return _run("eval", "tasks", "propose", "--graph", str(graph), "--evals", str(evals),
                "--out-dir", str(tmp_path / "out"), *options)


@pytest.fixture
def no_evals(tmp_path):
    path = tmp_path / "evals"
    path.mkdir()
    return path


def _refused(tmp_path, graph, evals, given):
    outcome = _propose(tmp_path, graph, evals, "--map", str(given))
    assert outcome.code == 2
    assert f"--map {given}" in outcome.err
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("shape", ["missing", "dangling-link", "symlink-loop"])
def test_a_given_map_that_is_not_there_is_refused(tmp_path, graph, no_evals, shape):
    given = tmp_path / "map.json"
    if shape != "missing":
        given.symlink_to(given if shape == "symlink-loop" else tmp_path / "nothing")
    _refused(tmp_path, graph, no_evals, given)


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a search permission to be missing")
def test_a_given_map_under_an_unsearchable_directory_is_refused(tmp_path, graph, no_evals):
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "map.json").write_text("{}", encoding="utf-8")
    locked.chmod(0o600)
    try:
        _refused(tmp_path, graph, no_evals, locked / "map.json")
    finally:
        locked.chmod(0o700)


def test_a_given_map_that_is_a_directory_keeps_the_readers_message(tmp_path, graph, no_evals):
    given = tmp_path / "map.json"
    given.mkdir()
    outcome = _propose(tmp_path, graph, no_evals, "--map", str(given))
    assert outcome.code == 2
    assert f"cannot draft Usage tasks: cannot read {given}" in outcome.err


def test_no_map_and_no_default_map_drafts_every_need(tmp_path, graph, no_evals):
    outcome = _propose(tmp_path, graph, no_evals)
    assert outcome.code == 0
    assert "Wrote 1 draft task(s)" in outcome.out


def test_a_given_map_covers_the_need_its_eval_grades(tmp_path, graph):
    evals = tmp_path / "evals.json"
    evals.write_text(json.dumps({"evals": [{"id": "e", "prompt": "e"}]}), encoding="utf-8")
    given = tmp_path / "elsewhere.json"
    with use_adapter(FakeAdapter('{"nodes": ["n1"]}')):
        assert _run("eval", "coverage", str(evals), "--graph", str(graph), "--map", str(given)).code == 0
    outcome = _propose(tmp_path, graph, evals, "--map", str(given))
    assert outcome.code == 0
    assert "Wrote 0 draft task(s)" in outcome.out
