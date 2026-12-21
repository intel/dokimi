# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The coverage map survives partial runs and visits to other suites."""

import json
from pathlib import Path

import pytest

from dokimi.cli import main
from dokimi.eval_coverage_map import default_map_path, read_map, read_pending
from dokimi.llm import FakeAdapter, use_adapter

_REPLY = '{"nodes": ["n1"]}'


@pytest.fixture
def graph(tmp_path):
    path = tmp_path / "graph.json"
    path.write_text(json.dumps({"artifact_name": "g", "nodes": [{"id": "n1", "text": "a", "path_class": "core"}]}))
    return path


def _suite(path: Path, *ids: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"evals": [{"id": name, "prompt": name} for name in ids]}))
    return path


def _run(monkeypatch, graph, suite, *options):
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "coverage", str(suite), "--graph", str(graph), *options])
    try:
        main()
    except SystemExit as exc:
        return exc.code
    return 0


def test_mapping_another_suite_keeps_prior_corrections_and_paid_draws(tmp_path, graph, monkeypatch, capsys):
    first = _suite(tmp_path / "first" / "evals.json", "save", "large file")
    second = _suite(tmp_path / "second" / "evals.json", "plot", "css")
    with use_adapter(FakeAdapter(respond=lambda request: _REPLY)) as mapper:
        options = ("--draws", "3")
        assert _run(monkeypatch, graph, first, *options, "--set", "save=", "--max-calls", "2") == 3
        assert _run(monkeypatch, graph, second, *options) == 0
        capsys.readouterr()
        before = len(mapper.requests)

        assert _run(monkeypatch, graph, first, *options) == 0

    assert len(mapper.requests) == before + 1 and "large file" in mapper.prompts[-1]
    assert "| css |" not in capsys.readouterr().out
    entries = read_map(default_map_path(graph))
    assert len(entries) == 4 and entries[("evals.json", "save")]["confirmed_by"] == "user"


def test_ctrl_c_preserves_complete_mappings_and_completed_draws(tmp_path, graph, monkeypatch, capsys):
    suite = _suite(tmp_path / "evals.json", "first", "second", "third")
    with use_adapter(FakeAdapter(_REPLY, _REPLY, _REPLY, _REPLY, KeyboardInterrupt())):
        try:
            status = _run(monkeypatch, graph, suite, "--draws", "3")
        except KeyboardInterrupt:
            status = None

    assert list(read_map(default_map_path(graph))) == [("evals.json", "first")]
    assert read_pending(default_map_path(graph))[("evals.json", "second")]["sets"] == [["n1"]]
    assert status == 3
    assert "interrupted" in capsys.readouterr().out

    with use_adapter(FakeAdapter(respond=lambda request: _REPLY)) as mapper:
        assert _run(monkeypatch, graph, suite, "--draws", "3") == 0
    assert len(mapper.requests) == 5



def test_interrupted_refresh_keeps_the_preceding_model_entries(tmp_path, graph, monkeypatch):
    suite = _suite(tmp_path / "evals.json", "first", "second")
    with use_adapter(FakeAdapter(_REPLY, _REPLY)):
        assert _run(monkeypatch, graph, suite) == 0
    with use_adapter(FakeAdapter(_REPLY)):
        assert _run(monkeypatch, graph, suite, "--draws", "3", "--max-calls", "1") == 3

    with use_adapter(FakeAdapter()) as mapper:
        assert _run(monkeypatch, graph, suite) == 0
    assert mapper.requests == []
