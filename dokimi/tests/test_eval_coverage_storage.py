# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Publication and cache behavior for the eval coverage command."""

import json
from types import SimpleNamespace

import pytest

from dokimi import cli, llm
from dokimi.artifacts import load_artifact
from dokimi.eval_coverage_map import default_map_path, read_map
from dokimi.metrics.usage import UsageRecord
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


def test_unwritable_map_path_is_rejected_before_model_calls(tmp_path, monkeypatch, capsys):
    graph = _graph(tmp_path)
    skill = _skill(tmp_path, [ROW])
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "coverage", str(skill), "--graph", str(graph),
                                    "--map", str(graph / "map.json")])
    mapper = llm.FakeAdapter()
    with llm.use_adapter(mapper), pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    assert "--map" in capsys.readouterr().err
    assert mapper.requests == []


def test_mapping_keeps_a_completed_unpriced_reply(tmp_path, capsys):
    skill, graph = _skill(tmp_path, [ROW]), _graph(tmp_path)
    mapper = llm.FakeAdapter('{"nodes": ["n1"]}')
    with llm.use_adapter(mapper):
        result = _run(capsys, str(skill), "--graph", str(graph), "--max-usd", "1", "--json")
        assert result.returncode == 3
        report = json.loads(result.stdout)
        assert report["data"]["mapper"]["stopped"] == "no_price"
        assert report["data"]["mapper"]["unmapped"] == 0
        assert report["data"]["evals"][0]["nodes"] == ["n1"]
        assert _run(capsys, str(skill), "--graph", str(graph)).returncode == 0
    assert len(mapper.requests) == 1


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
    assert read_map(default_map_path(graph))[("task", "example", "tasks/example", graph.name)]["nodes"] == ["n2"]


def test_coverage_map_publish_failure_preserves_paid_work_and_spend(tmp_path, monkeypatch, capsys):
    from dokimi import eval_coverage_map

    graph, skill = _graph(tmp_path), _skill(tmp_path, [ROW])
    output = default_map_path(graph)
    recovery = tmp_path / "recovery"
    recovery.mkdir()
    write_map = eval_coverage_map.write_map

    def fail_first(path, *args):
        if path == output:
            raise OSError("disk went offline")
        return write_map(path, *args)

    monkeypatch.setattr(eval_coverage_map, "write_map", fail_first)
    monkeypatch.setattr("tempfile.mkdtemp", lambda **kwargs: str(recovery))
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "coverage", str(skill), "--graph", str(graph), "--json"])
    mapper = llm.FakeAdapter('{"nodes": ["n1"]}', usage=UsageRecord(cost_usd=0.012))
    with llm.use_adapter(mapper), pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    result = json.loads(capsys.readouterr().out)
    assert result["cost"]["calls"] == len(mapper.requests) == 1
    assert result["cost"]["spent_usd"] == 0.012
    assert str(recovery) in result["error"]["message"]
    recovered_map = recovery / output.name
    assert read_map(recovered_map)[("evals.json", "save", "skill/evals/evals.json", f"../{graph.name}")]["nodes"] == ["n1"]
    with llm.use_adapter(llm.FakeAdapter()) as resumed:
        assert _run(capsys, str(skill), "--graph", str(graph), "--map", str(recovered_map)).returncode == 0
    assert resumed.requests == []


def test_coverage_report_publish_failure_keeps_call_accounting(tmp_path, monkeypatch, capsys):
    from dokimi import artifacts

    graph, skill = _graph(tmp_path), _skill(tmp_path, [ROW])
    write = artifacts.save_artifact

    def fail_report(kind, *args):
        if kind == "eval_coverage":
            raise OSError("disk went offline")
        return write(kind, *args)

    monkeypatch.setattr(artifacts, "save_artifact", fail_report)
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "coverage", str(skill), "--graph", str(graph), "--json",
                                    "--out", str(tmp_path / "report.json")])
    mapper = llm.FakeAdapter('{"nodes": ["n1"]}', usage=UsageRecord(cost_usd=0.012))
    with llm.use_adapter(mapper), pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    document = json.loads(capsys.readouterr().out)
    assert document["cost"]["calls"] == len(mapper.requests) == 1
    assert document["cost"]["spent_usd"] == 0.012


def test_capped_multidraw_resumes_its_unpriced_reply(tmp_path, capsys):
    skill, graph = _skill(tmp_path, [ROW]), _graph(tmp_path)
    first = llm.FakeAdapter('{"nodes": ["n1"]}')
    argv = [str(skill), "--graph", str(graph), "--draws", "3"]
    with llm.use_adapter(first):
        status = _run(capsys, *argv, "--max-usd", "1", "--json")
    assert status.returncode == 3
    sidecar = load_artifact("coverage_map", default_map_path(graph))
    assert sidecar["pending"][0]["sets"] == [["n1"]]
    remaining = llm.FakeAdapter('{"nodes": ["n1"]}', '{"nodes": ["n2"]}')
    with llm.use_adapter(remaining):
        assert _run(capsys, *argv).returncode == 0
    assert len(first.requests) == 1 and len(remaining.requests) == 2
    assert read_map(default_map_path(graph))[("evals.json", "save", "skill/evals/evals.json", graph.name)]["nodes"] == ["n1"]


@pytest.mark.parametrize("reply", [
    llm.Reply('{"nodes": ["n1"]}', usage=UsageRecord(), finish_reason="length"),
    llm.Reply('not JSON', usage=UsageRecord(), finish_reason="stop"),
])
def test_an_unusable_unpriced_reply_is_left_unmapped(tmp_path, capsys, reply):
    skill, graph = _skill(tmp_path, [ROW]), _graph(tmp_path)
    with llm.use_adapter(llm.FakeAdapter(reply)):
        status = _run(capsys, str(skill), "--graph", str(graph), "--max-usd", "1", "--json")
    assert status.returncode == 3
    assert json.loads(status.stdout)["data"]["mapper"]["unmapped"] == 1
    assert not read_map(default_map_path(graph))


@pytest.mark.parametrize("option", ["--map", "--out"])
def test_coverage_output_cannot_become_a_new_verifier_input(tmp_path, capsys, option):
    tasks = tmp_path / "tasks"
    task = tasks / "example"
    (task / "tests").mkdir(parents=True)
    (task / "task.toml").touch()
    (task / "instruction.md").write_text("Produce a result.", encoding="utf-8")
    output = task / "tests" / "artifact.json"
    mapper = llm.FakeAdapter('{"nodes": ["n1"]}')
    with llm.use_adapter(mapper):
        result = _run(capsys, str(tasks), "--graph", str(_graph(tmp_path)), option, str(output))
    assert result.returncode == 2
    assert "outside the verifier directories" in result.stderr
    assert not output.exists()
    assert mapper.requests == []
