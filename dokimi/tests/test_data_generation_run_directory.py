# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval personas discover` and `eval questions generate|analyze|refine|review --out-dir DIR` write a run
directory (#94 R2, R-18; docs/run-directories.md, `eval personas discover` and `eval questions`)."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from dokimi import cli, llm, llm_pricing
from dokimi.artifacts import INPUT_KINDS, load_artifact
from dokimi.commands.datagen_rundir import digest
from dokimi.metrics.usage import UsageRecord
from dokimi.questions import panel_reviewer, quality_analyzer
from dokimi.runner.plan import completeness

PERSONAS_REPLY = json.dumps({"personas": [
    {"id": "dev", "name": "Developer", "description": "Writes parallel code", "skill_level": "beginner",
     "concerns": ["speed"], "typical_questions": ["How do I start?"]}]})
QUESTIONS = ["How does parallel_for split a range?", "What does task_arena isolate?", "When is a grain size too small?"]
#: The leaf's argv after ``eval``, its artifact's kind and file in the run directory.
LEAVES = {
    "discover": (["personas", "discover", "--product", "oneTBB", "--description", "A threading library"],
                 "personas", "personas.v1.json"),
    "generate": (["questions", "generate", "--product", "oneTBB", "--personas", "personas.json",
                  "--topics", "topics.json"], "questions", "questions.v2.json"),
    "analyze": (["questions", "analyze", "--product", "oneTBB", "--questions", "questions.json", "--concurrency", "1"],
                "question_quality", "question_quality.v1.json"),
    "refine": (["questions", "refine", "--product", "oneTBB", "--questions", "questions.json"],
               "questions", "questions.v2.json"),
    "review": (["questions", "review", "--product", "oneTBB", "--questions", "questions.json", "--concurrency", "1"],
               "question_panel", "question_panel.v1.json"),
}


def _reply(cost: float = 0.001) -> tuple[str, UsageRecord]:
    """One classification or review vote: the analyzer and the panel read the keys they need."""
    text = json.dumps({"difficulty": "beginner", "trivial": False, "reason": "test", "flags": [],
                       "reasoning": "ok", "domain_expert": 80, "user_advocate": 80, "qa_engineer": 80})
    return text, UsageRecord(prompt_tokens=10, completion_tokens=5, cost_usd=cost)


@pytest.fixture
def work(tmp_path, monkeypatch) -> Path:
    """cwd ``tmp_path`` (the runs root its ``results/``), the inputs of every leaf there and every model call
    answered offline: the personas generator by a fake adapter, the question generator by a mock, the analyzer
    and the panel by ``_reply``, each priced at list price $0.001."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    monkeypatch.delenv("DOKIMI_RUN_ID", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-a-real-key")
    monkeypatch.setattr("dokimi.commands._shared.load_runtime_config", dict)
    (tmp_path / "personas.json").write_text(json.dumps({"personas": [
        {"id": "dev", "name": "Developer", "skill_level": "beginner"}]}), encoding="utf-8")
    (tmp_path / "topics.json").write_text('["parallel_for"]', encoding="utf-8")
    (tmp_path / "questions.json").write_text(json.dumps({"questions": [
        {"id": f"q{i}", "question": q, "difficulty": "beginner"} for i, q in enumerate(QUESTIONS)]}), encoding="utf-8")
    adapter = llm.FakeAdapter(respond=lambda _request: PERSONAS_REPLY)
    context = llm.use_adapter(adapter)
    context.__enter__()
    invoker = Mock(invoke=Mock(return_value=Mock(content=json.dumps(QUESTIONS[:2]))))
    monkeypatch.setattr("dokimi.questions.llm_gen.Invoker", Mock(return_value=invoker))
    monkeypatch.setattr(quality_analyzer, "llm_call_with_usage", lambda *a, **k: _reply())
    monkeypatch.setattr(panel_reviewer, "llm_call_with_usage", lambda *a, **k: _reply())
    monkeypatch.setattr(llm_pricing, "list_cost_usd", lambda *a, **k: 0.001)
    yield tmp_path
    context.__exit__(None, None, None)


def _cli(monkeypatch, *argv: str) -> int:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    try:
        cli.main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def _leaf(monkeypatch, leaf: str, *extra: str) -> int:
    return _cli(monkeypatch, "eval", *LEAVES[leaf][0], *extra)


def _ended(run_dir: Path) -> tuple[dict, dict, dict]:
    return (load_artifact("run", run_dir / "run.json"), load_artifact("plan", run_dir / "plan.v1.json"),
            load_artifact("result", run_dir / "result.v1.json"))


def _own(run: dict) -> list[dict]:
    """What run.json lists beside the plan and the result: the leaf's own artifacts."""
    return [a for a in run["artifacts"] if a["kind"] not in ("plan", "result")]


def _files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_out_dir_holds_run_json_the_plan_the_result_and_the_leafs_artifact(work, monkeypatch, leaf):
    """docs/run-directories.md: "the leaf's artifact is <schema_version>.json in DIR, listed in run.json"; the
    default output path is not written."""
    before = _files(work)
    assert _leaf(monkeypatch, leaf, "--out-dir", "out") == 0
    _, kind, name = LEAVES[leaf]
    run, plan, result = _ended(work / "out")
    assert run["status"] == "complete" and run["stop"] is None
    assert _own(run) == [{"kind": kind, "path": name}]
    # questions is an input kind, with no envelope (artifacts.INPUT_KINDS): run.json is what puts it in the run
    assert load_artifact(kind, work / "out" / name).get("run_id") == (None if kind in INPUT_KINDS else run["run_id"])
    assert completeness(plan, result).state == "complete"
    (cell,) = result["cells"]
    assert cell["status"] == "inconclusive" and cell["detail"].endswith("no verdict of its own")
    assert {c["task"] for c in plan["cells"]} == {"oneTBB"}
    assert _files(work) - before == {f"out/{f}" for f in ("run.json", "plan.v1.json", "result.v1.json", name)}


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_without_out_dir_the_leaf_writes_where_it_wrote_and_makes_no_run_directory(work, monkeypatch, leaf):
    assert _leaf(monkeypatch, leaf, "--out", "copy.json") == 0
    assert (work / "copy.json").is_file()
    assert not (work / "results").exists()
    assert not list(work.rglob("run.json"))


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_out_with_out_dir_gets_a_copy_written_after_the_run_ended(work, monkeypatch, leaf):
    assert _leaf(monkeypatch, leaf, "--out-dir", "out", "--out", "copy.json") == 0
    _, kind, name = LEAVES[leaf]
    copy, saved = load_artifact(kind, work / "copy.json"), load_artifact(kind, work / "out" / name)
    assert {k: v for k, v in copy.items() if k != "generated_at"} == {k: v for k, v in saved.items()
                                                                        if k != "generated_at"}
    assert _own(_ended(work / "out")[0]) == [{"kind": kind, "path": name}]  # the copy is not the run's


def test_the_plan_names_the_model_and_pins_the_input_by_its_content(work, monkeypatch):
    assert _leaf(monkeypatch, "review", "--out-dir", "a", "--model", "openai/m-1") == 0
    (work / "questions.json").write_text(json.dumps({"questions": QUESTIONS[:1]}), encoding="utf-8")
    assert _leaf(monkeypatch, "review", "--out-dir", "b", "--model", "openai/m-1") == 0
    plan_a, plan_b = _ended(work / "a")[1], _ended(work / "b")[1]
    assert plan_a["models"] == ["openai/m-1"] and plan_a["cells"][0]["arm"] == "questions review"
    assert plan_a["subjects"][0]["id"] == "--questions"
    assert plan_a["subjects"][0]["fingerprint"] != plan_b["subjects"][0]["fingerprint"]
    assert plan_a["suites"][0]["hash"] != plan_b["suites"][0]["hash"]


def test_the_plans_grader_pins_the_settings_that_change_the_artifact(work, monkeypatch):
    assert _leaf(monkeypatch, "refine", "--out-dir", "a") == 0
    assert _leaf(monkeypatch, "refine", "--out-dir", "b", "--sim-threshold", "0.5") == 0
    assert _leaf(monkeypatch, "refine", "--out-dir", "c", "--sim-threshold", "0.5") == 0
    grader = [_ended(work / d)[1]["grader"]["digest"] for d in "abc"]
    assert grader[0] != grader[1] == grader[2]
    assert _ended(work / "a")[1]["models"] == [None]  # no --fill-gaps: refine calls no model


#: The call each leaf makes inside its run, interrupted by a Ctrl-C.
INTERRUPTED = {
    "discover": "dokimi.personas.generator.PersonaGenerator.generate_personas",
    "generate": "dokimi.questions.llm_gen.QuestionGenerator.generate_questions",
    "analyze": "dokimi.questions.quality_analyzer.QuestionQualityAnalyzer.analyze",
    "refine": "dokimi.questions.refiner.QuestionRefiner.refine",
    "review": "dokimi.questions.panel_reviewer.QuestionPanelReviewer.review_questions",
}


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_a_ctrl_c_leaves_run_json_incomplete_and_a_result_with_the_cell_not_run(work, monkeypatch, leaf):
    """docs/run-directories.md, How a run ends: on Ctrl-C "run.json says incomplete and result.v1.json has
    not_run on every planned cell left"."""
    def interrupt(*_a, **_k):
        raise KeyboardInterrupt

    monkeypatch.setattr(INTERRUPTED[leaf], interrupt)
    with pytest.raises(KeyboardInterrupt):
        _leaf(monkeypatch, leaf, "--out-dir", "out")
    run, plan, result = _ended(work / "out")
    assert (run["status"], run["stop"]["reason"]) == ("incomplete", "interrupted")
    assert [c["status"] for c in result["cells"]] == ["not_run"]
    assert completeness(plan, result).state == "incomplete"


def test_a_spend_cap_mid_review_ends_the_run_incomplete_with_the_reviews_so_far(work, monkeypatch):
    """docs/run-directories.md: a stop the spend cap makes is "incomplete" with stop.reason spend_cap; the
    question_panel.v1.json rewritten after each question keeps the reviews made, --out gets its copy, and the leaf
    exits 3."""
    monkeypatch.setattr(panel_reviewer, "llm_call_with_usage", lambda *a, **k: _reply(cost=0.02))
    assert _leaf(monkeypatch, "review", "--out-dir", "out", "--out", "copy.json", "--max-usd", "0.07") == 3
    run, _, result = _ended(work / "out")
    assert load_artifact("question_panel", work / "copy.json") == load_artifact(
        "question_panel", work / "out" / "question_panel.v1.json")
    assert (run["status"], run["stop"]["reason"]) == ("incomplete", "spend_cap")
    assert _own(run) == [{"kind": "question_panel", "path": "question_panel.v1.json"}]
    report = load_artifact("question_panel", work / "out" / "question_panel.v1.json")
    assert (report["total"], report["planned"]) == (1, 3)
    assert [c["status"] for c in result["cells"]] == ["not_run"]


def test_a_spend_cap_mid_analysis_ends_the_run_incomplete_and_writes_no_report(work, monkeypatch):
    monkeypatch.setattr(quality_analyzer, "llm_call_with_usage", lambda *a, **k: _reply(cost=0.02))
    assert _leaf(monkeypatch, "analyze", "--out-dir", "out", "--max-usd", "0.03") == 1
    run, _, result = _ended(work / "out")
    assert (run["status"], run["stop"]["reason"]) == ("incomplete", "spend_cap")
    assert _own(run) == [] and not (work / "out" / "question_quality.v1.json").exists()
    assert [c["status"] for c in result["cells"]] == ["not_run"]


def test_every_call_failing_is_an_infra_error_and_the_run_ends_incomplete(work, monkeypatch):
    def fail(*_a, **_k):
        raise RuntimeError("boom")

    monkeypatch.setattr(quality_analyzer, "llm_call_with_usage", fail)
    assert _leaf(monkeypatch, "analyze", "--out-dir", "out") == 1
    run, _, result = _ended(work / "out")
    assert (run["status"], run["stop"]) == ("incomplete", None)
    (cell,) = result["cells"]
    assert (cell["status"], cell["detail"]) == ("infra_error", "0 of 3 questions classified")


def test_a_failed_persona_generation_records_its_error_and_exits_1(work, monkeypatch):
    with llm.use_adapter(llm.FakeAdapter(respond=lambda _request: "not json")):
        assert _leaf(monkeypatch, "discover", "--out-dir", "out") == 1
    run, _, result = _ended(work / "out")
    assert run["status"] == "incomplete" and _own(run) == []
    (cell,) = result["cells"]
    assert cell["status"] == "infra_error" and "unusable" in cell["detail"]


@pytest.mark.parametrize("leaf", ["discover", "analyze", "review", "refine"])
def test_a_dry_run_makes_no_run_directory(work, monkeypatch, leaf):
    assert _leaf(monkeypatch, leaf, "--out-dir", "out", "--dry-run") == 0
    assert not (work / "out").exists()


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_a_taken_out_dir_or_a_copy_in_a_run_is_refused_before_any_call(work, monkeypatch, capsys, leaf):
    """docs/run-directories.md: "a directory that is not new or empty, and a --out file in a run directory, are
    refused (exit 2) before anything is read or written"."""
    def no_call(*_a, **_k):
        pytest.fail("a model was called")

    monkeypatch.setattr(INTERRUPTED[leaf], no_call)
    (work / "taken").mkdir()
    (work / "taken" / "x").write_text("x", encoding="utf-8")
    assert _leaf(monkeypatch, leaf, "--out-dir", "taken") == 2
    assert "already exists" in capsys.readouterr().err
    assert _leaf(monkeypatch, leaf, "--out-dir", "out", "--out", "out/copy.json") == 2
    assert "is in a run directory" in capsys.readouterr().err
    assert sorted(p.name for p in (work / "taken").iterdir()) == ["x"] and not (work / "out").exists()


@pytest.mark.parametrize("leaf", ["analyze", "refine", "review"])
def test_a_taken_out_dir_is_refused_before_the_input_is_read(work, monkeypatch, capsys, leaf):
    (work / "taken").mkdir()
    (work / "taken" / "x").write_text("x", encoding="utf-8")
    (work / "questions.json").unlink()
    assert _leaf(monkeypatch, leaf, "--out-dir", "taken") == 2
    assert "run directory taken already exists" in capsys.readouterr().err


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_runs_list_show_export_and_rm_treat_the_directory_as_one_run(work, monkeypatch, capsysbinary, leaf):
    """docs/runs.md: `runs export RUN` bundles one run directory; runs list groups its files as one run."""
    for run_id in ("run-a", "run-b"):
        monkeypatch.setenv("DOKIMI_RUN_ID", run_id)
        assert _leaf(monkeypatch, leaf, "--out-dir", f"results/{run_id}") == 0
    monkeypatch.delenv("DOKIMI_RUN_ID")
    capsysbinary.readouterr()
    name = LEAVES[leaf][2]

    def out(*argv: str) -> bytes:
        assert _cli(monkeypatch, "runs", *argv) == 0
        return capsysbinary.readouterr().out

    listed = json.loads(out("list", "--json"))["data"]["runs"]
    assert sorted(r["run_id"] for r in listed) == ["run-a", "run-b"]
    # the leaf's artifact is in its run, an input kind (questions, no run_id) too, as run.json lists it
    assert {r["run_id"]: r["kinds"] for r in listed}["run-a"] == sorted({"plan", "result", "run", LEAVES[leaf][1]})
    text = out("list").decode()
    assert "no run_id" not in text and f"run-a/{name}" in text
    assert next(line for line in text.splitlines() if f"run-a/{name}" in line).split()[0] == "run-a"
    assert sorted(a["path"] for a in json.loads(out("show", "run-a", "--json"))["data"]["artifacts"]) == sorted(
        f"run-a/{f}" for f in ("plan.v1.json", "result.v1.json", "run.json", name))
    with tarfile.open(fileobj=io.BytesIO(out("export", "run-a")), mode="r:gz") as bundle:
        assert {Path(n).name for n in bundle.getnames()} == {"bundle.json", "run.json", "plan.v1.json",
                                                             "result.v1.json", name}
    out("rm", "run-a")
    assert list((work / "results" / "run-a").iterdir()) == []
    assert (work / "results" / "run-b" / "run.json").is_file()


def test_runs_gc_takes_the_question_set_a_run_lists_with_the_run(work, monkeypatch):
    """A questions artifact carries no run_id (artifacts.INPUT_KINDS); the run.json of its directory puts it
    in the run, so gc frees the directory as rm does (docs/run-directories.md, `eval questions`)."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "old")
    assert _leaf(monkeypatch, "generate", "--out-dir", "results/old") == 0
    monkeypatch.delenv("DOKIMI_RUN_ID")
    (work / "results" / "loose.json").write_text((work / "results/old/questions.v2.json").read_text(), "utf-8")
    assert _cli(monkeypatch, "runs", "gc", "--older-than", "0d") == 0  # every run ended before now
    assert list((work / "results" / "old").iterdir()) == []
    assert (work / "results" / "loose.json").is_file()  # in no run's directory: no run takes it


def _read(monkeypatch, capsys, leaf: str, flag: str, ref: str, *extra: str) -> dict[str, Any]:
    """The --json document of ``leaf`` reading ``ref`` for ``flag``."""
    argv = [a if a not in ("questions.json", "personas.json") else ref for a in LEAVES[leaf][0]]
    assert flag in argv
    capsys.readouterr()
    assert _cli(monkeypatch, "eval", *argv, *extra) == 0
    return json.loads(capsys.readouterr().out) if "--json" in extra else {}


@pytest.mark.parametrize("ref", ["gen", "results/gen"], ids=["name", "directory"])
@pytest.mark.parametrize("reader", ["analyze", "review"])
def test_questions_run_reads_the_questions_a_generate_run_lists(work, monkeypatch, capsys, ref, reader):
    """docs/runs.md, Reading a run: "the run_id or the name ... or a run's directory" reads the artifact of the
    kind the command reads, which the run's run.json lists."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "gen")
    assert _leaf(monkeypatch, "generate", "--out-dir", "results/gen") == 0
    monkeypatch.delenv("DOKIMI_RUN_ID")
    doc = _read(monkeypatch, capsys, reader, "--questions", ref, "--json")
    assert doc["data"]["total"] == 2  # the generated set (two questions), not questions.json (three)


def test_generate_personas_run_reads_the_personas_a_discover_run_lists(work, monkeypatch, capsys):
    monkeypatch.setenv("DOKIMI_RUN_ID", "found")
    assert _leaf(monkeypatch, "discover", "--out-dir", "results/found") == 0
    monkeypatch.delenv("DOKIMI_RUN_ID")
    _read(monkeypatch, capsys, "generate", "--personas", "found", "--out-dir", "gen")
    listed = load_artifact("personas", work / "results/found/personas.v1.json")["personas"]
    (personas,) = [s for s in _ended(work / "gen")[1]["subjects"] if s["id"] == "--personas"]
    assert personas["fingerprint"] == digest(listed)  # the run's personas, not personas.json
    assert digest(listed) != digest(json.loads((work / "personas.json").read_text())["personas"])


def test_refine_questions_run_reads_the_set_a_refine_run_lists(work, monkeypatch, capsys):
    monkeypatch.setenv("DOKIMI_RUN_ID", "refined")
    assert _leaf(monkeypatch, "refine", "--out-dir", "results/refined") == 0
    monkeypatch.delenv("DOKIMI_RUN_ID")
    _read(monkeypatch, capsys, "refine", "--questions", "refined", "--out-dir", "again")
    first = load_artifact("questions", work / "results/refined/questions.v2.json")["questions"]
    again = load_artifact("questions", work / "again/questions.v2.json")["questions"]
    assert [q["question"] for q in again] == [q["question"] for q in first]


def test_a_run_that_has_not_ended_complete_is_refused_as_an_input(work, monkeypatch, capsys):
    """docs/runs.md: "A run that has not ended complete ... exits 2"."""
    def interrupt(*_a, **_k):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(INTERRUPTED["generate"], interrupt)
        with pytest.raises(KeyboardInterrupt):
            _leaf(m, "generate", "--out-dir", "results/stopped")
    capsys.readouterr()
    argv = [a if a != "questions.json" else "results/stopped" for a in LEAVES["analyze"][0]]
    assert _cli(monkeypatch, "eval", *argv) == 2
    assert "incomplete" in capsys.readouterr().err


def test_save_analysis_in_a_run_directory_is_listed_and_not_written_beside_the_personas(work, monkeypatch):
    """docs/run-directories.md: `personas discover` keeps persona_analysis.v1.json with --save-analysis in DIR."""
    from dokimi.personas.analyzer import PersonaAnalyzer

    analysis = PersonaAnalyzer.create_minimal_analysis(library_name="oneTBB", description="A threading library")
    monkeypatch.setattr(PersonaAnalyzer, "analyze_repository", lambda self, _repo: analysis)
    assert _cli(monkeypatch, "eval", "personas", "discover", "--product", "oneTBB", "--repo", "a/b",
                "--save-analysis", "--out-dir", "out") == 0
    run, _, result = _ended(work / "out")
    assert _own(run) == [{"kind": "persona_analysis", "path": "persona_analysis.v1.json"},
                         {"kind": "personas", "path": "personas.v1.json"}]
    assert load_artifact("persona_analysis", work / "out" / "persona_analysis.v1.json")["run_id"] == run["run_id"]
    assert not (work / "personas").exists()
    assert [c["status"] for c in result["cells"]] == ["inconclusive"]


def test_refine_fill_gaps_refuses_a_set_it_cannot_extend_before_the_run_directory(work, monkeypatch, capsys):
    """A set the gap filler would refuse is exit 2 with no directory left, as with --max-usd."""
    def no_call(*_a, **_k):
        pytest.fail("a model was called")

    monkeypatch.setattr("dokimi.questions.refiner.GapFiller.fill", no_call)
    (work / "questions.json").write_text(json.dumps({"questions": [
        {"id": "q0", "question": QUESTIONS[0], "difficulty": "beginner", "category": 5}]}), encoding="utf-8")
    assert _leaf(monkeypatch, "refine", "--fill-gaps", "--out-dir", "out") == 2
    assert "validation failed" in capsys.readouterr().err
    assert not (work / "out").exists()


def _reject(*_a, **_k):
    from dokimi.artifacts import ArtifactValidationError

    raise ArtifactValidationError("schema says no")


#: Where each leaf's save meets its schema, and the extra flags that reach it.
REJECTED = {
    "discover": ("dokimi.personas.generator.PersonaGenerator.save_personas", []),
    "analysis": ("dokimi.personas.analyzer.PersonaAnalyzer.save_analysis", ["--save-analysis"]),
    "analyze": ("dokimi.questions.quality_analyzer.QuestionQualityAnalyzer.save_report", []),
    "review": ("dokimi.questions.panel_reviewer.save_artifact", []),
}


@pytest.mark.parametrize("case", sorted(REJECTED))
def test_a_save_the_schema_refuses_records_the_cell_invalid_and_exits_1(work, monkeypatch, case):
    """docs/run-directories.md: "A set the save refuses is `invalid` (exit 1)"."""
    from dokimi.personas.analyzer import PersonaAnalyzer

    target, extra = REJECTED[case]
    monkeypatch.setattr(target, _reject)
    analysis = PersonaAnalyzer.create_minimal_analysis(library_name="oneTBB", description="A threading library")
    monkeypatch.setattr(PersonaAnalyzer, "analyze_repository", lambda self, _repo: analysis)
    argv = (["personas", "discover", "--product", "oneTBB", "--repo", "a/b"] if case == "analysis"
            else LEAVES[case][0])
    assert _cli(monkeypatch, "eval", *argv, *extra, "--out-dir", "out") == 1
    run, _, result = _ended(work / "out")
    (cell,) = result["cells"]
    assert run["status"] == "incomplete"
    assert cell["status"] == "invalid" and "schema says no" in cell["detail"]


def test_runs_show_path_and_baseline_save_count_a_listed_question_set_in_its_run(work, monkeypatch, capsys):
    """The run of a questions file with no run_id is the one whose run.json lists it (docs/runs.md)."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "gen")
    assert _leaf(monkeypatch, "generate", "--out-dir", "results/gen") == 0
    monkeypatch.delenv("DOKIMI_RUN_ID")
    (work / "results" / "loose.json").write_text((work / "results/gen/questions.v2.json").read_text(), "utf-8")
    capsys.readouterr()
    assert _cli(monkeypatch, "runs", "show", "gen/questions.v2.json") == 0
    assert "in run gen, whose run.json lists it" in capsys.readouterr().out
    assert _cli(monkeypatch, "runs", "show", "loose.json") == 0
    assert "run_id:     - (an input kind: no envelope)\n" in capsys.readouterr().out
    assert _cli(monkeypatch, "runs", "baseline", "save", "b1", "gen") == 0
    assert "(4 artifacts)" in capsys.readouterr().out


@pytest.mark.parametrize("token_args", [["--github-token", "ghp_secret"], ["--github-token=ghp_secret"],
                                        ["--github-tok", "ghp_secret"]])
def test_a_github_token_on_the_command_line_is_not_kept_in_the_run(work, monkeypatch, capsysbinary, token_args):
    """run.json keeps argv, and an export ships it: the token's value is replaced (docs/run-directories.md)."""
    from dokimi.personas.analyzer import PersonaAnalyzer

    analysis = PersonaAnalyzer.create_minimal_analysis(library_name="oneTBB", description="A threading library")
    monkeypatch.setattr(PersonaAnalyzer, "analyze_repository", lambda self, _repo: analysis)
    argv = ["eval", "personas", "discover", "--product", "oneTBB", "--repo", "a/b", *token_args, "--out-dir", "out"]
    assert _cli(monkeypatch, *argv) == 0
    run, _, _ = _ended(work / "out")
    assert run["argv"] == [a.replace("ghp_secret", "<redacted>") for a in argv]
    assert not [p for p in _files(work / "out") if "ghp_secret" in (work / "out" / p).read_text("utf-8")]


def _gap_fill_fails(*_a, **_k):
    raise RuntimeError("401 bad key")


@pytest.mark.parametrize(("call", "ended", "detail", "code"), [
    (_gap_fill_fails, ("incomplete", "infra_error"), "0 questions; 3 of 3 gap-fill calls failed", 1),
    (lambda *_a, **_k: json.dumps(["How do I start a task?"]), ("complete", "inconclusive"),
     "3 questions; 0 of 3 gap-fill calls failed; no verdict of its own", 0)])
def test_refine_fill_gaps_is_an_infra_error_when_every_gap_fill_call_failed(work, monkeypatch, call, ended, detail,
                                                                          code):
    """docs/run-directories.md: `infra_error` when every call failed, and the command exits 1 once it has saved;
    a fill that came back is `inconclusive` and exits 0."""
    monkeypatch.setattr("dokimi.questions.refiner.llm_call", call)
    (work / "questions.json").write_text('{"questions": []}', encoding="utf-8")
    assert _leaf(monkeypatch, "refine", "--fill-gaps", "--out-dir", "out") == code
    run, _, result = _ended(work / "out")
    (cell,) = result["cells"]
    assert ((run["status"], cell["status"]), cell["detail"]) == (ended, detail)


def test_runs_show_reads_no_run_json_linked_outside_the_root(work, monkeypatch, capsys):
    """docs/runs.md: nothing outside the root is read; a run.json linked there puts no question set in a run."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "gen")
    assert _leaf(monkeypatch, "generate", "--out-dir", "results/gen") == 0
    record = work / "results" / "gen" / "run.json"
    (work / "elsewhere.json").write_bytes(record.read_bytes())
    record.unlink()
    record.symlink_to(work / "elsewhere.json")
    capsys.readouterr()
    assert _cli(monkeypatch, "runs", "show", "gen/questions.v2.json") == 0
    out = capsys.readouterr().out
    assert "run_id:     - (an input kind: no envelope)\n" in out and "in run gen" not in out
