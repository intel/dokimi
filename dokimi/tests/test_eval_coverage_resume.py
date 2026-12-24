# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The coverage map survives partial runs and visits to other suites."""

import json
from pathlib import Path
from shutil import copytree

import pytest

from dokimi.cli import main
from dokimi.eval_coverage import load_graph, read_eval_rows
from dokimi.eval_coverage_map import default_map_path, fresh_entries, read_map, read_pending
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
    assert len(entries) == 4 and entries[("evals.json", "save", "first/evals.json", graph.name)]["confirmed_by"] == "user"


@pytest.mark.parametrize("linked", [False, True], ids=["separate-manifests", "linked-manifest"])
def test_matching_suite_ids_keep_distinct_corrections_and_draws(tmp_path, graph, monkeypatch, linked):
    first = _suite(tmp_path / "first" / "evals.json", "1", "2")
    second = _suite(tmp_path / "second" / "evals.json", "1", "2")
    if linked:
        second.unlink()
        try:
            second.symlink_to(first)
        except OSError:
            pytest.skip("symlinks unavailable")
    with use_adapter(FakeAdapter(respond=lambda request: _REPLY)) as mapper:
        options = ("--draws", "3")
        assert _run(monkeypatch, graph, first.parent, *options, "--set", "1=", "--max-calls", "2") == 3
        assert len(mapper.requests) == 2

        assert _run(monkeypatch, graph, second.parent, *options) == 0
        assert len(mapper.requests) == 8

        assert _run(monkeypatch, graph, first, *options) == 0
        assert len(mapper.requests) == 9

    graph_doc = load_graph(graph)
    map_path = default_map_path(graph)
    first_entries = fresh_entries(graph_doc, read_eval_rows(first.parent, graph_path=graph), map_path)
    second_entries = fresh_entries(graph_doc, read_eval_rows(second, graph_path=graph), map_path)
    assert [(e["id"], e["nodes"], e["confirmed_by"]) for e in first_entries] == [
        ("1", [], "user"), ("2", ["n1"], "model"),
    ]
    assert [(e["id"], e["nodes"], e["confirmed_by"]) for e in second_entries] == [
        ("1", ["n1"], "model"), ("2", ["n1"], "model"),
    ]


def test_pathless_map_reuses_model_work_and_keeps_old_corrections_unassigned(tmp_path, graph, monkeypatch, capsys):
    suite = _suite(tmp_path / "evals.json", "correction", "complete", "pending")
    map_path = default_map_path(graph)
    with use_adapter(FakeAdapter(respond=lambda request: _REPLY)):
        assert _run(monkeypatch, graph, suite, "--draws", "3", "--set", "correction=", "--max-calls", "5") == 3
    old_map = json.loads(map_path.read_text())
    for entry in old_map["entries"] + old_map["pending"]:
        del entry["source_path"]
        entry.pop("graph_path", None)
    map_path.write_text(json.dumps(old_map))

    complete = read_eval_rows(suite, graph_path=graph)[1:2]
    assert fresh_entries(load_graph(graph), complete, map_path)[0]["nodes"] == ["n1"]
    with use_adapter(FakeAdapter(respond=lambda request: _REPLY)) as mapper:
        assert _run(monkeypatch, graph, suite, "--draws", "3") == 0
    assert len(mapper.requests) == 4  # three fresh draws for the correction, one to complete the paid row
    assert "1 legacy correction(s) lack a source path" in capsys.readouterr().err
    entries = read_map(map_path)
    assert entries[("evals.json", "correction")]["confirmed_by"] == "user"
    assert entries[("evals.json", "correction", "evals.json", graph.name)]["confirmed_by"] == "model"
    assert ("evals.json", "complete") not in entries
    assert set(read_pending(map_path)) <= {("evals.json", "pending", "evals.json", graph.name)}


def _strip_paths(map_path: Path) -> None:
    old_map = json.loads(map_path.read_text())
    for entry in old_map["entries"]:
        del entry["source_path"], entry["graph_path"]
    map_path.write_text(json.dumps(old_map))


@pytest.mark.parametrize("delete_first", [False, True], ids=["after-migration", "before-migration"])
def test_pathless_map_drops_migrated_and_deleted_records(tmp_path, graph, monkeypatch, capsys, delete_first):
    suite = _suite(tmp_path / "evals.json", "1", "2")
    map_path = default_map_path(graph)
    with use_adapter(FakeAdapter(_REPLY, _REPLY)):
        assert _run(monkeypatch, graph, suite) == 0
    _strip_paths(map_path)
    with use_adapter(FakeAdapter()) as mapper:
        if not delete_first:
            assert _run(monkeypatch, graph, suite) == 0
            assert set(read_map(map_path)) == {("evals.json", name, "evals.json", graph.name) for name in "12"}
        _suite(suite, "1")
        capsys.readouterr()
        assert _run(monkeypatch, graph, suite, "--json") == 0
    assert mapper.requests == []
    assert json.loads(capsys.readouterr().out)["data"]["mapper"]["removed_entries"] == 1
    assert list(read_map(map_path)) == [("evals.json", "1", "evals.json", graph.name)]


def test_pathless_map_keeps_records_another_suite_does_not_match(tmp_path, graph, monkeypatch):
    first = _suite(tmp_path / "first" / "evals.json", "1", "2")
    second = _suite(tmp_path / "second" / "evals.json", "1")
    map_path = default_map_path(graph)
    with use_adapter(FakeAdapter(_REPLY, _REPLY)):
        assert _run(monkeypatch, graph, first) == 0
    _strip_paths(map_path)
    second.write_text(json.dumps({"evals": [{"id": "1", "prompt": "other"}]}))
    with use_adapter(FakeAdapter(_REPLY)):
        assert _run(monkeypatch, graph, second) == 0
    assert {("evals.json", "1"), ("evals.json", "2")} <= set(read_map(map_path))


def test_pathless_map_preserves_records_written_for_another_graph(tmp_path, graph, monkeypatch, capsys):
    first = _suite(tmp_path / "first" / "evals.json", "keep")
    second = _suite(tmp_path / "second" / "evals.json", "other")
    second_graph = tmp_path / "other-graph.json"
    graph_doc = json.loads(graph.read_text())
    graph_doc["nodes"][0]["text"] = "a different need"
    second_graph.write_text(json.dumps(graph_doc))
    map_path = default_map_path(graph)
    options = ("--map", str(map_path))
    with use_adapter(FakeAdapter(_REPLY, _REPLY)):
        assert _run(monkeypatch, graph, first, *options) == 0
        assert _run(monkeypatch, second_graph, second, *options) == 0
    _strip_paths(map_path)

    capsys.readouterr()
    with use_adapter(FakeAdapter()) as mapper:
        assert _run(monkeypatch, graph, first, *options, "--json") == 0
    assert mapper.requests == []
    assert json.loads(capsys.readouterr().out)["data"]["mapper"]["removed_entries"] == 0
    assert set(read_map(map_path)) == {
        ("evals.json", "keep", "first/evals.json", graph.name),
        ("evals.json", "other"),
    }


def test_pathless_map_keeps_a_legacy_correction_when_another_suite_shares_a_row(tmp_path, graph, monkeypatch):
    first = _suite(tmp_path / "first" / "evals.json", "1", "2")
    second = _suite(tmp_path / "second" / "evals.json", "1")
    map_path = default_map_path(graph)
    with use_adapter(FakeAdapter(_REPLY)):
        assert _run(monkeypatch, graph, first, "--set", "2=") == 0
    _strip_paths(map_path)

    with use_adapter(FakeAdapter()) as mapper:
        assert _run(monkeypatch, graph, second) == 0
    assert mapper.requests == []
    assert read_map(map_path)[("evals.json", "2")]["confirmed_by"] == "user"


def test_shared_map_keeps_corrections_and_draws_for_separate_copies_of_a_graph(tmp_path, graph, monkeypatch):
    first = _suite(tmp_path / "first" / "evals" / "evals.json", "1", "2")
    second = _suite(tmp_path / "second" / "evals" / "evals.json", "1", "2")
    first_graph = first.parents[1] / graph.name
    second_graph = second.parents[1] / graph.name
    first_graph.write_bytes(graph.read_bytes())
    second_graph.write_bytes(graph.read_bytes())
    options = ("--map", str(tmp_path / "shared.json"), "--draws", "3")

    with use_adapter(FakeAdapter(respond=lambda request: _REPLY)) as mapper:
        assert _run(monkeypatch, first_graph, first, *options, "--set", "1=", "--max-calls", "2") == 3
        assert _run(monkeypatch, second_graph, second, *options) == 0
        assert _run(monkeypatch, first_graph, first, *options) == 0
        assert len(mapper.requests) == 9


def test_a_copied_graph_cannot_claim_a_correction_from_a_deleted_graph(tmp_path, graph, monkeypatch):
    first = _suite(tmp_path / "first" / "evals.json", "1")
    second = _suite(tmp_path / "second" / "evals.json", "1")
    first_graph, second_graph = first.parent / graph.name, second.parent / graph.name
    first_graph.write_bytes(graph.read_bytes())
    second_graph.write_bytes(graph.read_bytes())
    shared = tmp_path / "shared.json"
    with use_adapter(FakeAdapter()):
        assert _run(monkeypatch, first_graph, first, "--map", str(shared), "--set", "1=") == 0
    first_graph.unlink()

    with use_adapter(FakeAdapter(_REPLY)) as mapper:
        assert _run(monkeypatch, second_graph, second, "--map", str(shared)) == 0
    assert len(mapper.requests) == 1
    assert {e["confirmed_by"] for e in read_map(shared).values()} == {"user", "model"}


def test_copied_suite_reuses_its_own_map(tmp_path, graph, monkeypatch):
    project = tmp_path / "project"
    suite = _suite(project / "evals.json", "corrected", "paid")
    old_graph = graph.rename(project / graph.name)
    with use_adapter(FakeAdapter(_REPLY)):
        assert _run(monkeypatch, old_graph, suite, "--set", "corrected=") == 0

    copy = copytree(project, tmp_path / "copy")
    graph_copy = copy / graph.name
    map_copy = default_map_path(graph_copy)
    before = map_copy.read_bytes()
    with use_adapter(FakeAdapter()) as mapper:
        assert _run(monkeypatch, graph_copy, copy / suite.name) == 0
    assert mapper.requests == []
    assert map_copy.read_bytes() == before


def test_moving_only_the_graph_does_not_transfer_a_suite_correction(tmp_path, graph, monkeypatch):
    first = _suite(tmp_path / "first" / "evals.json", "same")
    second = _suite(tmp_path / "second" / "evals.json", "same")
    old_graph = graph.rename(first.parent / graph.name)
    options = ("--map", str(tmp_path / "shared.json"))
    with use_adapter(FakeAdapter()):
        assert _run(monkeypatch, old_graph, first, *options, "--set", "same=") == 0
    moved_graph = old_graph.rename(second.parent / old_graph.name)

    with use_adapter(FakeAdapter(_REPLY)) as mapper:
        assert _run(monkeypatch, moved_graph, second, *options) == 0
        assert _run(monkeypatch, moved_graph, first, *options) == 0
    assert len(mapper.requests) == 1
    entries = read_map(tmp_path / "shared.json").values()
    assert {(e["source_path"], e["confirmed_by"]) for e in entries} == {
        ("../first/evals.json", "user"), ("evals.json", "model"),
    }


def test_moving_a_graph_preserves_its_correction_when_the_old_directory_is_removed(tmp_path, graph, monkeypatch):
    suite = _suite(tmp_path / "suite" / "evals.json", "1")
    old_dir = tmp_path / "graphs"
    old_dir.mkdir()
    old_graph = graph.rename(old_dir / graph.name)
    map_path = tmp_path / "results" / "shared.json"
    map_path.parent.mkdir()
    options = ("--map", str(map_path))
    with use_adapter(FakeAdapter()):
        assert _run(monkeypatch, old_graph, suite, *options, "--set", "1=") == 0
    moved_graph = old_graph.rename(tmp_path / graph.name)
    old_dir.rmdir()

    with use_adapter(FakeAdapter(_REPLY)) as mapper:
        assert _run(monkeypatch, moved_graph, suite, *options) == 0
    assert mapper.requests == []
    entry, = read_map(map_path).values()
    assert entry["confirmed_by"] == "user"


def test_shared_map_prunes_deleted_rows_and_draws_only_from_the_suite_read(tmp_path, graph, monkeypatch, capsys):
    first = _suite(tmp_path / "first" / "evals.json", "keep", "deleted", "pending")
    second = _suite(tmp_path / "second" / "evals.json", "keep", "deleted", "pending")
    map_path = default_map_path(graph)
    options = ("--draws", "3", "--set", "keep=", "--set", "deleted=", "--max-calls", "1")
    with use_adapter(FakeAdapter(_REPLY, _REPLY)):
        assert _run(monkeypatch, graph, first, *options) == 3
        assert _run(monkeypatch, graph, second, *options) == 3
    capsys.readouterr()

    _suite(first, "keep")
    with use_adapter(FakeAdapter()) as mapper:
        assert _run(monkeypatch, graph, first, "--draws", "3", "--json") == 0
    assert mapper.requests == []
    assert json.loads(capsys.readouterr().out)["data"]["mapper"]["removed_entries"] == 1
    assert {(e["source_path"], e["id"]) for e in read_map(map_path).values()} == {
        ("first/evals.json", "keep"), ("second/evals.json", "keep"), ("second/evals.json", "deleted"),
    }
    assert {(e["source_path"], e["id"]) for e in read_pending(map_path).values()} == {("second/evals.json", "pending")}


@pytest.mark.parametrize("external_map", [False, True], ids=["default-map", "external-map"])
def test_moving_suite_with_graph_keeps_map_reusable(tmp_path, graph, monkeypatch, external_map):
    project = tmp_path / "project"
    suite = _suite(project / "skill" / "evals.json", "corrected", "paid")
    old_graph = graph.rename(project / graph.name)
    options = ("--map", str(tmp_path / "external.json")) if external_map else ()
    with use_adapter(FakeAdapter(_REPLY)):
        assert _run(monkeypatch, old_graph, suite, *options, "--set", "corrected=") == 0

    relocated = project.rename(tmp_path / "relocated")
    new_graph = relocated / graph.name
    new_suite = relocated / suite.relative_to(project)
    out = tmp_path / "proposed"
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "tasks", "propose", "--graph", str(new_graph),
                                    "--evals", str(new_suite), "--out-dir", str(out), *options])
    with use_adapter(FakeAdapter()) as mapper:
        main()
        assert _run(monkeypatch, new_graph, new_suite, *options) == 0
    assert mapper.requests == []


def test_ctrl_c_preserves_complete_mappings_and_completed_draws(tmp_path, graph, monkeypatch, capsys):
    suite = _suite(tmp_path / "evals.json", "first", "second", "third")
    with use_adapter(FakeAdapter(_REPLY, _REPLY, _REPLY, _REPLY, KeyboardInterrupt())):
        try:
            status = _run(monkeypatch, graph, suite, "--draws", "3")
        except KeyboardInterrupt:
            status = None

    assert list(read_map(default_map_path(graph))) == [("evals.json", "first", "evals.json", graph.name)]
    assert read_pending(default_map_path(graph))[("evals.json", "second", "evals.json", graph.name)]["sets"] == [["n1"]]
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


@pytest.mark.parametrize("change", ["model", "draws"])
def test_a_capped_rerun_with_other_settings_keeps_the_paid_draws_of_rows_it_never_reaches(tmp_path, graph, monkeypatch, change):
    suite = _suite(tmp_path / "evals.json", "first", "second")
    other = ("--draws", "3", "--extract-model", "amazon-bedrock/other-model") if change == "model" else ("--draws", "5")
    with use_adapter(FakeAdapter(respond=lambda request: _REPLY)) as mapper:
        assert _run(monkeypatch, graph, suite, "--draws", "3", "--max-calls", "5") == 3  # second holds two paid draws
        assert _run(monkeypatch, graph, suite, *other, "--max-calls", "1") == 3  # stops on first
        assert [len(r["sets"]) for r in read_pending(default_map_path(graph)).values()] == [2, 1]
        before = len(mapper.requests)

        assert _run(monkeypatch, graph, suite, "--draws", "3") == 0

    assert len(mapper.requests) == before + 1 and "second" in mapper.prompts[-1]
    assert read_pending(default_map_path(graph)) == {}


@pytest.mark.parametrize("edited", ["eval", "graph"])
def test_paid_draws_for_an_edited_eval_or_graph_are_dropped(tmp_path, graph, monkeypatch, edited):
    suite = _suite(tmp_path / "evals.json", "first", "second")
    with use_adapter(FakeAdapter(respond=lambda request: _REPLY)):
        assert _run(monkeypatch, graph, suite, "--draws", "3", "--max-calls", "5") == 3
        if edited == "eval":
            suite.write_text(json.dumps({"evals": [{"id": name, "prompt": "new"} for name in ("first", "second")]}))
        else:
            graph.write_text(graph.read_text().replace('"text": "a"', '"text": "b"'))
        assert _run(monkeypatch, graph, suite, "--draws", "3", "--max-calls", "1") == 3
    assert [r["id"] for r in read_pending(default_map_path(graph)).values()] == ["first"]


def test_propose_and_skill_coverage_name_an_evals_file_without_an_evals_key(tmp_path, graph, monkeypatch, capsys):
    suite = tmp_path / "evals.json"
    suite.write_text(json.dumps({"cases": [{"id": "a", "prompt": "a"}]}))
    skill = tmp_path / "SKILL.md"
    skill.write_text("---\nname: s\ndescription: d\n---\nAlways run the tests.\n")

    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "tasks", "propose", "--graph", str(graph), "--evals", str(suite),
                                     "--out-dir", str(tmp_path / "drafts")])
    main()
    assert "Warning: " in (err := capsys.readouterr().err) and "'cases'" in err

    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "skill-coverage", str(skill), str(suite)])
    with use_adapter(FakeAdapter()) as mapper, pytest.raises(SystemExit) as stop:
        main()
    assert stop.value.code == 2 and mapper.requests == []
    assert "'cases'" in capsys.readouterr().err
