# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Publication and cache behavior for the eval coverage command."""

import json
from types import SimpleNamespace

import pytest

from dokimi import cli, llm
from dokimi.eval_coverage_map import default_map_path, read_map
from tests.cli_refusal import refusal

ROW = {"id": "save", "prompt": "save a dpnp array", "expected_output": "uses asnumpy"}


def _graph(tmp_path):
    graph = tmp_path / "need_graph.json"
    graph.write_text(json.dumps({"artifact_name": "sample", "nodes": [
        {"id": "n1", "text": "Save an array", "path_class": "core"},
        {"id": "n2", "text": "Handle a large file", "path_class": "core"},
    ]}), encoding="utf-8")
    return graph


def _skill(tmp_path, rows):
    skill = tmp_path / "skill"
    (skill / "evals").mkdir(parents=True)
    (skill / "evals" / "evals.json").write_text(json.dumps({"evals": rows}), encoding="utf-8")
    return skill


def _run(capsys, *argv):
    args = cli.build_parser().parse_args(["eval", "coverage", *argv])
    with refusal() as outcome:
        args.func(args)
    output = capsys.readouterr()
    return SimpleNamespace(returncode=outcome.code, stdout=output.out, stderr=output.err)


@pytest.mark.parametrize("option", ["--out", "--map"])
@pytest.mark.parametrize("rejected_sibling", [False, True])
def test_coverage_outputs_protect_referenced_fixtures(tmp_path, capsys, option, rejected_sibling):
    name = "artifact.rejected" if rejected_sibling else "artifact"
    skill = _skill(tmp_path, [{**ROW, "files": [name]}])
    fixture = skill / name
    fixture.write_text("value\n1\n", encoding="utf-8")
    output = skill / "artifact"
    before = fixture.read_bytes()
    mapper = llm.FakeAdapter()
    with llm.use_adapter(mapper):
        result = _run(capsys, str(skill), "--graph", str(_graph(tmp_path)), option, str(output))
    assert result.returncode == 2
    assert fixture.read_bytes() == before
    assert mapper.requests == []


def test_coverage_report_cannot_alias_the_map_by_hard_link(tmp_path, capsys):
    skill, graph = _skill(tmp_path, [ROW]), _graph(tmp_path)
    mapper = llm.FakeAdapter('{"nodes": ["n1"]}')
    with llm.use_adapter(mapper):
        assert _run(capsys, str(skill), "--graph", str(graph)).returncode == 0
    sidecar = default_map_path(graph)
    before = sidecar.read_bytes()
    report = tmp_path / "report.json"
    try:
        report.hardlink_to(sidecar)
    except (NotImplementedError, OSError):
        pytest.skip("hard links unavailable")
    result = _run(capsys, str(skill), "--graph", str(graph), "--out", str(report))
    assert result.returncode == 2
    assert sidecar.read_bytes() == before


@pytest.mark.parametrize("layout,grader", [
    ("harbor", "check.py"),
    ("harbor", "tests/helpers/assertions.py"),
    ("benchflow", "verifier/test.sh"),
    ("terminal-bench", "run-tests.sh"),
])
def test_task_verifier_changes_invalidate_mapping_and_are_described(tmp_path, capsys, layout, grader):
    tasks = tmp_path / "tasks"
    task = tasks / "example"
    task.mkdir(parents=True)
    if layout == "harbor":
        (task / "task.toml").touch()
        (task / "instruction.md").write_text("Produce a result.", encoding="utf-8")
    elif layout == "benchflow":
        (task / "task.md").write_text("---\nschema_version: '1.3'\n---\nProduce a result.\n", encoding="utf-8")
    else:
        (task / "task.yaml").write_text("instruction: Produce a result.\nparser_name: pytest\n", encoding="utf-8")
        (task / "run-tests.sh").touch()
    source = task / grader
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("# needs first", encoding="utf-8")
    graph = _graph(tmp_path)
    mapper = llm.FakeAdapter('{"nodes": ["n1"]}', '{"nodes": ["n2"]}')
    with llm.use_adapter(mapper):
        assert _run(capsys, str(tasks), "--graph", str(graph)).returncode == 0
        source.write_text("# needs changed", encoding="utf-8")
        assert _run(capsys, str(tasks), "--graph", str(graph)).returncode == 0
    assert len(mapper.requests) == 2
    assert grader in mapper.prompts[1] and "# needs changed" in mapper.prompts[1]
    assert read_map(default_map_path(graph))[("task", "example")]["nodes"] == ["n2"]
