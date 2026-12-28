# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""#2292: a file from a user or the repository under evaluation holding a number the parser cannot convert is
refused as a malformed file is, not left to a traceback. None of the changed readers reads TOML."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from repo_eval_fixture import make_repo

from dokimi import cli, llm
from dokimi.artifacts import RUN_ID_ENV, save_artifact
from dokimi.harnesses import load_task
from dokimi.harnesses.registry import create_harness
from dokimi.process import FakeRunner, reply
from dokimi.repos.manifest import _read_task_json
from dokimi.repos.source_errors import SourceArgumentError, SourceError, _NoSuchPath
from dokimi.runs.rundir import open_run
from tests.unconvertible_numbers import CONTROL, SHAPES, YAML_SHAPES, json_with_number

ARTIFACT_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "artifacts"


def _cli(monkeypatch, capsys, *argv) -> tuple[int, str, str]:
    """``dokimi *argv`` with every model call failing the test: (exit code, stdout, stderr)."""
    monkeypatch.setattr(sys, "argv", ["dokimi", *map(str, argv)])
    model = llm.FakeAdapter()
    code = 0
    with llm.use_adapter(model):
        try:
            cli.main()
        except SystemExit as stop:
            code = stop.code or 0
    assert model.requests == []
    out, err = capsys.readouterr()
    return code, out, err


def _catalog(root: Path) -> Path:
    for name, text in (("perf", "profile a slow binary with perf"), ("db", "tune a slow database query")):
        folder = root / "skills" / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {text}\n---\n\n# B\n", encoding="utf-8")
    return root


def _routing(tmp_path, monkeypatch, capsys, queries: bytes) -> tuple[int, str, str]:
    path = tmp_path / "queries.json"
    path.write_bytes(queries)
    return _cli(monkeypatch, capsys, "catalog", "routing", _catalog(tmp_path / "catalog"), "--queries-by-skill", path,
                "--model", "openai/gpt-4o-mini", "--out", tmp_path / "o.json")


@pytest.mark.parametrize("value", SHAPES.values(), ids=SHAPES)
def test_routing_refuses_a_queries_file_holding_the_number(tmp_path, monkeypatch, capsys, value):
    code, _out, err = _routing(tmp_path, monkeypatch, capsys,
                               json_with_number({"perf": ["profile it"]}, value).encode())
    assert code == 2
    assert f"Error: {tmp_path / 'queries.json'}: not JSON: " in err and "Traceback" not in err
    assert not (tmp_path / "o.json").exists()


def test_routing_reads_a_float_past_the_range_as_a_number(tmp_path, monkeypatch, capsys):
    code, _out, err = _routing(tmp_path, monkeypatch, capsys,
                               json_with_number({"perf": ["profile it"]}, CONTROL).encode())
    assert code == 2
    assert "the queries for 'n' must be a list of strings" in err


def test_routing_reads_a_valid_queries_file(tmp_path, monkeypatch, capsys):
    path = tmp_path / "queries.json"
    path.write_text('{"perf": ["profile a slow binary"]}', encoding="utf-8")
    code, _out, _err = _cli(monkeypatch, capsys, "catalog", "routing", _catalog(tmp_path / "catalog"),
                            "--queries-by-skill", path, "--out", tmp_path / "o.json")
    assert code == 0
    assert json.loads((tmp_path / "o.json").read_text(encoding="utf-8"))["result"]["lexical"]["confusion"]["perf"]


@pytest.mark.parametrize("queries, message", [
    (b'{"perf": ["a"], "perf": ["b"]}', "Error: {path}: skill 'perf' appears more than once\n"),
    (b"\xff\xfe\x00bad", "Error: cannot read the queries: "),
], ids=["repeated-key", "not-utf8"])
def test_routing_keeps_the_message_of_the_other_value_errors_of_its_read(tmp_path, monkeypatch, capsys, queries,
                                                                         message):
    code, _out, err = _routing(tmp_path, monkeypatch, capsys, queries)
    assert code == 2
    assert message.format(path=tmp_path / "queries.json") in err


def _novelty(seed: int, lenient: float) -> dict:
    return {"artifact": {"ref": "skill:/s/a"}, "k0": {"lenient": lenient, "strict": lenient}, "model": "m",
            "run_config": {"seed": seed}, "cost": {"replayed_calls": 0}}


def _retest(tmp_path, monkeypatch, capsys, texts: dict[str, str], layout: str) -> tuple[int, str, str]:
    """``content novelty retest`` on two runs, each a file or a directory holding one ``novelty.json``."""
    paths = {}
    for side, text in texts.items():
        path = tmp_path / side / "item" / "novelty.json"
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")
        paths[side] = path if layout == "file" else tmp_path / side
    return _cli(monkeypatch, capsys, "content", "novelty", "retest", "--baseline", paths["baseline"],
                "--retest", paths["retest"], "--out-dir", tmp_path / "out")


@pytest.mark.parametrize("value", SHAPES.values(), ids=SHAPES)
@pytest.mark.parametrize("side", ["baseline", "retest"])
@pytest.mark.parametrize("layout", ["file", "directory"])
def test_retest_refuses_a_run_holding_the_number(tmp_path, monkeypatch, capsys, layout, side, value):
    texts = {"baseline": json.dumps(_novelty(0, 0.2)), "retest": json.dumps(_novelty(2, 0.4))}
    texts[side] = json_with_number(_novelty(0, 0.2), value)
    code, _out, err = _retest(tmp_path, monkeypatch, capsys, texts, layout)
    assert code == 2
    assert f"Error: cannot read {tmp_path / side / 'item' / 'novelty.json'}: " in err and "Traceback" not in err
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("layout", ["file", "directory"])
def test_retest_pairs_runs_holding_a_float_past_the_range(tmp_path, monkeypatch, capsys, layout):
    texts = {"baseline": json_with_number(_novelty(0, 0.2), CONTROL), "retest": json.dumps(_novelty(2, 0.4))}
    code, _out, _err = _retest(tmp_path, monkeypatch, capsys, texts, layout)
    assert code == 0
    assert json.loads((tmp_path / "out" / "retest.json").read_text(encoding="utf-8"))["n_items"] == 1


ANSWERS = {"answers": [{"question_id": "q1", "question_text": "q?", "with_docs": {"answer": "with"},
                        "without_docs": {"answer": "without"}}]}


def _eval(knowledge: bool) -> dict:
    row = {"question_id": "q1", "question_text": "q?", "difficulty": "easy", "without_docs": {"aggregate": 60.0}}
    if knowledge:
        return {"run_metadata": {"run_intent": "knowledge"}, "evaluations": [row]}
    return {"evaluations": [{**row, "with_docs": {"aggregate": 80.0}, "delta": 20.0}]}


def _sidecar_answers(tmp_path, monkeypatch, capsys, knowledge: bool, where: str, answers: str) -> list:
    """``report eval`` of an eval whose answers are the file beside it, or a run's: the sidecar's answer texts."""
    monkeypatch.chdir(tmp_path)
    if where == "sibling":
        (tmp_path / "eval").mkdir()
        (tmp_path / "answers").mkdir()
        target, path = tmp_path / "eval" / "demo.json", tmp_path / "answers" / "demo.json"
        target.write_text(json.dumps(_eval(knowledge)), encoding="utf-8")
    else:
        monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv(RUN_ID_ENV, "r-1")
            run = open_run(Path("results"), name="nightly")
            fixture = json.loads((ARTIFACT_FIXTURES / "answers.v1.json").read_text(encoding="utf-8"))
            data = json.loads((ARTIFACT_FIXTURES / "eval.v1.json").read_text(encoding="utf-8"))
            data["evaluations"] = _eval(knowledge)["evaluations"]
            data["run_metadata"] = _eval(knowledge).get("run_metadata", {})
            save_artifact("eval", data, run.artifact_path("eval"))
            save_artifact("answers", fixture, run.artifact_path("answers"))
            run.finish("complete")
        target, path = "nightly", run.artifact_path("answers")
    path.write_text(answers, encoding="utf-8")
    code, _out, err = _cli(monkeypatch, capsys, "report", "eval", "--product", "P", "--eval", target,
                           "--out", "r.md")
    assert code == 0 and "Traceback" not in err
    assert Path("r.md").stat().st_size > 0
    records = json.loads(Path("r.qa.json").read_text(encoding="utf-8"))["records"]
    return [(r["with_docs_answer"], r["without_docs_answer"]) for r in records]


@pytest.mark.parametrize("value", SHAPES.values(), ids=SHAPES)
@pytest.mark.parametrize("where", ["sibling", "run"])
@pytest.mark.parametrize("knowledge", [False, True], ids=["two-condition", "knowledge"])
def test_report_eval_writes_no_answers_for_an_answers_file_holding_the_number(tmp_path, monkeypatch, capsys,
                                                                              knowledge, where, value):
    answers = json_with_number(ANSWERS, value)
    assert _sidecar_answers(tmp_path, monkeypatch, capsys, knowledge, where, answers) == [(None, None)]


@pytest.mark.parametrize("where", ["sibling", "run"])
@pytest.mark.parametrize("knowledge", [False, True], ids=["two-condition", "knowledge"])
def test_report_eval_reads_answers_holding_a_float_past_the_range(tmp_path, monkeypatch, capsys, knowledge, where):
    answers = json_with_number(ANSWERS, CONTROL)
    expected = [(None, "without")] if knowledge else [("with", "without")]
    assert _sidecar_answers(tmp_path, monkeypatch, capsys, knowledge, where, answers) == expected


def _check(tmp_path, monkeypatch, capsys, value: str) -> tuple[int, str, str]:
    """``eval check --schema-only`` on a repository whose ``fix_add/task.json`` has the extra key ``n``."""
    root, _base = make_repo(tmp_path)
    path = root / ".agent-eval" / "tasks" / "fix_add" / "task.json"
    path.write_text(json_with_number(json.loads(path.read_text(encoding="utf-8")), value), encoding="utf-8")
    return _cli(monkeypatch, capsys, "eval", "check", root, "--schema-only")


@pytest.mark.parametrize("value", SHAPES.values(), ids=SHAPES)
def test_schema_only_check_reports_a_task_json_holding_the_number(tmp_path, monkeypatch, capsys, value):
    code, _out, err = _check(tmp_path, monkeypatch, capsys, value)
    assert code == 1
    assert "error: .agent-eval/tasks/fix_add/task.json: not valid JSON: " in err and "Traceback" not in err


def test_schema_only_check_accepts_a_task_json_holding_a_float_past_the_range(tmp_path, monkeypatch, capsys):
    code, out, _err = _check(tmp_path, monkeypatch, capsys, CONTROL)
    assert code == 0
    assert "tasks: 2" in out


class _Tree:
    """A tree whose read of any path raises ``error``."""

    def __init__(self, error: Exception):
        self.error = error

    def resolve(self, path):
        return path

    def read_text(self, path):
        raise self.error


def test_a_failed_git_show_still_leaves_the_task_json_reader():
    failed = SourceError("git show failed")
    with pytest.raises(SourceError) as caught:
        _read_task_json(_Tree(failed), "t/task.json")
    assert caught.value is failed


@pytest.mark.parametrize("error", [SourceArgumentError, _NoSuchPath])
def test_a_path_the_tree_refuses_is_still_reported_as_unreadable(error):
    assert _read_task_json(_Tree(error("path escapes")), "t/task.json") == (None, "cannot read task.json: path escapes")


def _install(tmp_path, monkeypatch, capsys, text: str) -> tuple[int, str, str]:
    manifest = tmp_path / "m.yaml"
    manifest.write_text(text, encoding="utf-8")
    return _cli(monkeypatch, capsys, "eval", "install", manifest, "--dry-run", "--out-dir", tmp_path / "out")


@pytest.mark.parametrize("value", [*YAML_SHAPES.values(), " 2026-99-99"], ids=[*YAML_SHAPES, "impossible-date"])
def test_install_refuses_a_manifest_holding_a_value_pyyaml_cannot_build(tmp_path, monkeypatch, capsys, value):
    code, _out, err = _install(tmp_path, monkeypatch, capsys, f"product: x\nn:{value}\n")
    assert code == 2
    assert f"Error: {tmp_path / 'm.yaml'}: not valid YAML: " in err and "Traceback" not in err
    assert not (tmp_path / "out").exists()


def test_install_reads_a_manifest_holding_a_float_past_the_range(tmp_path, monkeypatch, capsys):
    code, _out, _err = _install(tmp_path, monkeypatch, capsys, f"product: x\nn: {CONTROL}\n")
    assert code == 0
    assert json.loads((tmp_path / "out" / "install.json").read_text(encoding="utf-8"))["product"] == "x"


def _load(skill: str, extra: str = "") -> str:
    event = {"type": "tool_call", "kind": "other", "title": "Load skill", "status": "completed",
             "raw_input": {"skill": skill}, "raw_output": f"Launching skill: {skill}", "tool_call_id": skill}
    return json_with_number(event, extra) if extra else json.dumps(event)


def _skills_loaded(tmp_path, monkeypatch, value: str) -> list[str]:
    """``BenchflowHarness.run`` over a rollout whose trajectory holds the number on its middle line."""
    task = tmp_path / "sb-task"
    for part in ("environment", "oracle", "verifier"):
        (task / part).mkdir(parents=True)
    (task / "task.md").write_text("---\nschema_version: '1.3'\n---\nDo it.\n", encoding="utf-8")
    for var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "no_proxy", "NO_PROXY"):
        monkeypatch.delenv(var, raising=False)

    def bench(call):
        argv = list(call.argv)
        if argv[:3] != ["bench", "eval", "run"]:
            return None
        rollout = Path(argv[argv.index("--jobs-dir") + 1]) / "job" / "sb-task__1"
        (rollout / "trajectory").mkdir(parents=True)
        (rollout / "result.json").write_text(json.dumps({"task_name": "sb-task", "rewards": {"reward": 1.0}}),
                                             encoding="utf-8")
        (rollout / "trajectory" / "acp_trajectory.jsonl").write_text(
            "\n".join([_load("before"), _load("middle", value), _load("after")]) + "\n", encoding="utf-8")
        return reply("")

    result = create_harness("benchflow:claude-agent-acp", runner=FakeRunner(bench)).run(
        load_task(task), output_dir=tmp_path / "o")
    return result.metrics["skills_loaded"]


@pytest.mark.parametrize("value", SHAPES.values(), ids=SHAPES)
def test_benchflow_skips_a_trajectory_line_holding_the_number(tmp_path, monkeypatch, value):
    assert _skills_loaded(tmp_path, monkeypatch, value) == ["before", "after"]


def test_benchflow_reads_a_trajectory_line_holding_a_float_past_the_range(tmp_path, monkeypatch):
    assert _skills_loaded(tmp_path, monkeypatch, CONTROL) == ["before", "middle", "after"]
