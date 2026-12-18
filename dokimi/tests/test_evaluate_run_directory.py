# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`evaluate` and `benchmark run|batch` write a run directory (#94 R2, R-5; docs/run-directories.md)."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import pytest

from dokimi import cli
from dokimi.artifacts import load_artifact
from dokimi.eval import arm_runner as arm_runner_mod
from dokimi.orchestrator import pipeline as pipeline_mod
from dokimi.runner.plan import completeness

USAGE = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}
TWO = [{"id": "q1", "question": "How do I parallelize a loop?"},
       {"id": "q2", "question": "How do I sum an array in parallel?"}]
REGISTRY = ("products:\n  first:\n    name: First\n    description: d\n"
            "  second:\n    name: Second\n    description: d\n")


class _Docs:
    def resolve_library_id(self, product):
        return "lib/id"

    def get_library_docs(self, library_id, query, **kwargs):
        return [{"source": "docs/a.md", "content": f"About {query}: use parallel_for."}]


class _Judge:
    """Scores an answer given documents 70, one without 50."""

    def __init__(self, **kwargs):
        self.model, self.provider = kwargs["model"], kwargs["provider"]

    def score_answer(self, **kwargs):
        return {"aggregate": 50.0 if kwargs["context"].startswith("(No documentation") else 70.0}


@pytest.fixture
def offline(tmp_path, monkeypatch) -> Path:
    """No network and no model: one doc for every question, answers numbered, the judge above; no personas or
    generated questions, so a run answers the --questions / --questions-from file."""
    from dokimi.eval import reranker as reranker_mod

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DOKIMI_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(reranker_mod, "SENTENCE_TRANSFORMERS_AVAILABLE", False)
    monkeypatch.setattr(pipeline_mod, "create_doc_source_client", lambda source: _Docs())
    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "_discover_personas", lambda self: {"personas": []})
    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "_generate_questions", lambda self, personas: [])
    monkeypatch.setattr("dokimi.eval.Judge", _Judge)
    monkeypatch.setattr("dokimi.questions.QuestionValidator._deduplicate", lambda self, qs, protect=None: (qs, []))
    _answers_until(monkeypatch, crash_on_call=0)
    (tmp_path / "q.json").write_text(json.dumps({"product": "lib", "questions": TWO}), encoding="utf-8")
    (tmp_path / "products.yaml").write_text(REGISTRY, encoding="utf-8")
    return tmp_path


def _answers_until(monkeypatch, crash_on_call: int) -> None:
    """Every answer call returns an answer, until call *crash_on_call*, which is interrupted (Ctrl-C)."""
    calls = []

    def call(**kwargs):
        calls.append(kwargs)
        if len(calls) == crash_on_call:
            raise KeyboardInterrupt
        return f"answer {len(calls)}", USAGE

    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", call)


def _main(monkeypatch, *argv: str) -> None:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    cli.main()


def _evaluate(monkeypatch, *extra: str) -> None:
    _main(monkeypatch, "evaluate", "--product", "lib", "--description", "d", "--questions", "q.json",
          "--out-dir", "work", *extra)


def _benchmark(monkeypatch, command: str, *extra: str) -> None:
    _main(monkeypatch, "benchmark", command, "--registry", "products.yaml", *extra)


def _ended(run_dir: Path) -> tuple[dict, dict, dict]:
    return (load_artifact("run", run_dir / "run.json"), load_artifact("plan", run_dir / "plan.v1.json"),
            load_artifact("result", run_dir / "result.v1.json"))


def _listed(record: dict) -> dict[str, str]:
    return {a["path"]: a["kind"] for a in record["artifacts"]}


def test_evaluate_keeps_its_files_in_a_run_directory_and_where_they_were(offline, monkeypatch, capsys):
    """docs/run-directories.md, `evaluate` and `benchmark`: the output directory is as before, and the run
    directory under the runs root gets the questions, answers, eval and report this run wrote."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "eval-1")
    _evaluate(monkeypatch)

    run_dir = offline / "runs" / "eval-1"
    record, plan, result = _ended(run_dir)
    assert (record["status"], record["stop"]) == ("complete", None)
    assert _listed(record) == {"plan.v1.json": "plan", "result.v1.json": "result", "questions.v2.json": "questions",
                               "answers.v1.json": "answers", "eval.v1.json": "eval"}
    work = offline / "work"
    for name, kept in (("questions.v2.json", "questions/lib.json"), ("answers.v1.json", "answers/lib.json"),
                       ("eval.v1.json", "eval/lib.json"), ("report.md", "reports/lib.md")):
        assert (run_dir / name).read_bytes() == (work / kept).read_bytes(), name
    assert load_artifact("eval", run_dir / "eval.v1.json")["run_id"] == "eval-1"
    # one pipeline run: its baseline and docs arm, scored but with no verdict
    assert [(c["arm"], c["task"], c["rep"]) for c in plan["cells"]] == [("baseline", "lib", 1), ("docs", "lib", 1)]
    assert [(c["status"], c["detail"]) for c in result["cells"]] == [
        ("inconclusive", "average score 50.0"), ("inconclusive", "average score 70.0")]
    assert completeness(plan, result).complete
    assert plan["grader"]["id"].startswith("judge:") and plan["subjects"][0]["id"] == "context7"
    out = capsys.readouterr().out
    assert f"Run directory: {run_dir}" in out and f"Run:        {run_dir}" in out


def test_each_run_gets_its_own_directory_and_copies_only_what_it_wrote(offline, monkeypatch):
    """"A run never writes into another run's directory": a second run, on the same output directory, is a
    directory of its own; a file it did not write (a stale eval a failed run left in place) is not its."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "eval-1")
    _evaluate(monkeypatch)
    monkeypatch.setenv("DOKIMI_RUN_ID", "eval-2")

    def fail(self, *args, **kwargs):
        raise RuntimeError("no answers today")

    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "_generate_answers", fail)
    with pytest.raises(SystemExit) as exit_:
        _evaluate(monkeypatch)

    assert exit_.value.code == 1
    record, plan, result = _ended(offline / "runs" / "eval-2")
    # exit 1 ends the run by its cells, as a verdict's would: a failed pipeline run is infra_error, not measured
    assert (record["status"], record["stop"]) == ("incomplete", None)
    assert _listed(record) == {"plan.v1.json": "plan", "result.v1.json": "result", "questions.v2.json": "questions"}
    assert {(c["status"], c["detail"]) for c in result["cells"]} == {("infra_error", "RuntimeError: no answers today")}
    assert (offline / "work" / "eval" / "lib.json").is_file()  # eval-1's, left where it was
    assert _ended(offline / "runs" / "eval-1")[0]["status"] == "complete"


def test_ctrl_c_leaves_the_run_incomplete_with_a_result_and_the_answered_questions(offline, monkeypatch):
    """docs/run-directories.md, "How a run ends": Ctrl-C is `incomplete`, `interrupted`, the cells left
    `not_run`; the checkpoint with the questions answered so far is kept in the run directory."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "stopped")
    _answers_until(monkeypatch, crash_on_call=3)

    with pytest.raises(KeyboardInterrupt):
        _evaluate(monkeypatch)

    run_dir = offline / "runs" / "stopped"
    record, plan, result = _ended(run_dir)
    assert (record["status"], record["stop"]["reason"]) == ("incomplete", "interrupted")
    assert {c["status"] for c in result["cells"]} == {"not_run"}
    assert not completeness(plan, result).complete
    assert _listed(record)["answers.partial.json"] == "arms"
    kept = json.loads((run_dir / "answers.partial.json").read_text(encoding="utf-8"))
    assert kept["schema_version"] == "arms.v1" and kept["partial"] == {"questions_requested": 2, "questions_recorded": 1}


def test_a_run_directory_is_one_run_for_runs_list_export_show_and_rm(offline, monkeypatch, capsysbinary):
    """runs list groups it as one run, runs export moves it whole, runs show and rm take its artifacts and no
    other (docs/runs.md)."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "eval-1")
    _evaluate(monkeypatch)
    monkeypatch.delenv("DOKIMI_RUN_ID")
    capsysbinary.readouterr()

    def out(*argv: str) -> bytes:
        _main(monkeypatch, "runs", *argv)
        return capsysbinary.readouterr().out

    assert [r["run_id"] for r in json.loads(out("list", "--json"))["data"]["runs"]] == ["eval-1"]
    with tarfile.open(fileobj=io.BytesIO(out("export", "eval-1")), mode="r:gz") as bundle:
        names = sorted(n for n in bundle.getnames() if n.startswith("run/"))
    assert names == ["run/answers.v1.json", "run/eval.v1.json", "run/plan.v1.json", "run/questions.v2.json",
                     "run/result.v1.json", "run/run.json"]
    shown = json.loads(out("show", "eval-1", "--json"))["data"]
    assert {a["kind"] for a in shown["artifacts"]} == {"run", "plan", "result", "answers", "eval", "questions"}
    out("rm", "eval-1")
    # questions are an input kind, with no run_id, which the run's run.json lists (docs/runs.md); the report has no kind
    assert sorted(p.name for p in (offline / "runs" / "eval-1").iterdir()) == ["report.md"]


def test_report_eval_reads_the_eval_of_a_run(offline, monkeypatch):
    """`--eval RUN` (docs/runs.md): the run's one eval artifact, read as the file itself would be."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "eval-1")
    _evaluate(monkeypatch)
    monkeypatch.delenv("DOKIMI_RUN_ID")

    _main(monkeypatch, "report", "eval", "--eval", "eval-1", "--product", "lib", "--out", "from-run.md")
    _main(monkeypatch, "report", "eval", "--eval", "work/eval/lib.json", "--product", "lib", "--out", "from-file.md")

    # past the heading, which names the product by the eval's file name (eval.v1 for a run's), and
    # without the minute `_Generated:` stamp: the two reports may be written on either side of a minute
    from_run, from_file = ([line for line in (offline / name).read_text(encoding="utf-8").split("\n")[1:]
                            if not line.startswith("_Generated:")] for name in ("from-run.md", "from-file.md"))
    assert from_run == from_file
    # the answers beside the run's eval reach the Q&A sidecar, as the answers/ file beside eval/ does
    assert "answer 1" in (offline / "from-run.qa.json").read_text(encoding="utf-8")
    assert "answer 1" in (offline / "from-file.qa.json").read_text(encoding="utf-8")


def test_benchmark_batch_is_one_run_with_a_directory_per_library(offline, monkeypatch, capsys):
    """One run for the batch: each library's files under `<key>/`; a library that fails is `infra_error`, the
    batch goes on and exits 1, and the run ends `incomplete` by its cells."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "batch")
    real = pipeline_mod.EvaluationPipeline._generate_answers

    def first_fails(self, *args, **kwargs):
        if self.product_key == "first":
            raise RuntimeError("first is down")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "_generate_answers", first_fails)
    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "_read_question_inputs", lambda self: None)
    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "_questions_step",
                        lambda self, personas, reused, results: (list(TWO), False))
    with pytest.raises(SystemExit) as exit_:
        _benchmark(monkeypatch, "batch", "--libraries", "first,second", "--out-dir", "work")

    assert exit_.value.code == 1
    record, plan, result = _ended(offline / "runs" / "batch")
    assert (record["status"], record["stop"]) == ("incomplete", None)
    statuses = {(c["task"], c["arm"]): s["status"] for c, s in zip(plan["cells"], result["cells"], strict=True)}
    assert statuses == {("first", "baseline"): "infra_error", ("first", "docs"): "infra_error",
                        ("second", "baseline"): "inconclusive", ("second", "docs"): "inconclusive"}
    listed = _listed(record)
    assert listed["second/eval.v1.json"] == "eval" and listed["second/answers.v1.json"] == "answers"
    assert not any(path.startswith("first/") and kind in ("answers", "eval") for path, kind in listed.items())
    assert (offline / "runs" / "batch" / "second" / "report.md").read_bytes() == \
        (offline / "work" / "second_final" / "reports" / "second.md").read_bytes()


def test_benchmark_run_reps_keeps_each_pass_in_its_own_subdirectory(offline, monkeypatch):
    """`--reps N`: N planned passes, each in `rep<i>/` of the run directory, as each is in `<out>_run<i>`."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "reps")
    _benchmark(monkeypatch, "run", "--library", "first", "--questions-from", "q.json", "--reps", "2",
               "--out-dir", "work")

    record, plan, result = _ended(offline / "runs" / "reps")
    assert record["status"] == "complete"
    assert sorted((c["rep"], c["arm"]) for c in plan["cells"]) == [(1, "baseline"), (1, "docs"),
                                                                   (2, "baseline"), (2, "docs")]
    for i in (1, 2):
        assert (offline / "runs" / "reps" / f"rep{i}" / "eval.v1.json").read_bytes() == \
            (offline / f"work_run{i}" / "eval" / "first.json").read_bytes()
    assert plan["suites"][0]["reasons"] == ["questions from q.json"]


@pytest.mark.parametrize("where", ["eval-1", "eval-1/work"])
@pytest.mark.parametrize(("command", "reps"), [("evaluate", ()), ("benchmark", ()), ("benchmark", ("--reps", "2"))])
def test_an_out_dir_in_a_run_directory_is_refused_before_the_run(offline, monkeypatch, capsys, command, reps,
                                                                 where):
    """"A run never writes into another run's directory": an --out-dir that is one, or is in one, exits 2, and
    no run starts; with --reps too, whose passes write <out>_run<i> beside it."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "eval-1")
    _evaluate(monkeypatch)
    monkeypatch.setenv("DOKIMI_RUN_ID", "eval-2")
    inside = str(offline / "runs" / where)
    before = sorted(p.name for p in (offline / "runs" / "eval-1").iterdir())

    with pytest.raises(SystemExit) as exit_:
        if command == "evaluate":
            _main(monkeypatch, "evaluate", "--product", "lib", "--description", "d", "--out-dir", inside)
        else:
            _benchmark(monkeypatch, "run", "--library", "first", "--out-dir", inside, *reps)

    assert exit_.value.code == 2
    assert "is in a run directory" in capsys.readouterr().err
    assert not (offline / "runs" / "eval-2").exists()
    assert sorted(p.name for p in (offline / "runs" / "eval-1").iterdir()) == before


def test_an_out_dir_under_the_runs_root_is_still_one_baseline(offline, monkeypatch, capsys):
    """benchmark's default --out-dir (results/<key>_final) is under the default runs root, so the run's eval is
    there twice; `baseline:NAME` reads the one its run.json lists (docs/runs.md, "Reading a baseline")."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "r1")
    _benchmark(monkeypatch, "run", "--library", "first", "--questions-from", "q.json", "--out-dir", "runs/first_final")
    capsys.readouterr()

    _main(monkeypatch, "runs", "show", "r1", "--json")
    shown = json.loads(capsys.readouterr().out)["data"]
    assert sorted(a["path"] for a in shown["artifacts"] if a["kind"] == "eval") == [
        "first_final/eval/first.json", "r1/eval.v1.json"]
    _main(monkeypatch, "runs", "baseline", "save", "main", "r1")
    monkeypatch.setenv("DOKIMI_RUN_ID", "r2")
    _main(monkeypatch, "baseline", "compare", "--baseline", "baseline:main", "--eval", "runs/r1/eval.v1.json")

    out = capsys.readouterr().out
    assert "Comparing against baseline: baseline:main" in out and "Avg delta" in out


def test_steps_sharing_a_run_id_take_a_name_each(offline, monkeypatch, capsys):
    """docs/run-directories.md: "Steps that share one DOKIMI_RUN_ID (a CI job's) take a --name each: the second
    run of one id is refused (exit 2)"; with --name it is <runs root>/NAME, its run_id still the shared one."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "ci-123")
    _evaluate(monkeypatch)
    with pytest.raises(SystemExit) as exit_:
        _benchmark(monkeypatch, "run", "--library", "first", "--questions-from", "q.json", "--out-dir", "work2")
    assert exit_.value.code == 2
    assert "ci-123 already exists" in capsys.readouterr().err

    _evaluate(monkeypatch, "--name", "step-2")
    _benchmark(monkeypatch, "run", "--library", "first", "--questions-from", "q.json", "--out-dir", "work2",
               "--name", "step-3")
    for name, directory in ((None, "ci-123"), ("step-2", "step-2"), ("step-3", "step-3")):
        record = load_artifact("run", offline / "runs" / directory / "run.json")
        assert (record["name"], record["run_id"], record["status"]) == (name, "ci-123", "complete")


def test_a_baseline_of_steps_sharing_a_run_id_names_each_eval_instead_of_picking_one(offline, monkeypatch, capsys):
    """Two named steps of one DOKIMI_RUN_ID are two run.json files of one id: `baseline:NAME` refuses (exit 2)
    and names both evals rather than comparing against whichever step it found first."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "ci")
    _main(monkeypatch, "evaluate", "--product", "lib", "--description", "d", "--questions", "q.json",
          "--out-dir", "wa", "--name", "a")
    _main(monkeypatch, "evaluate", "--product", "lib", "--description", "d", "--questions", "q.json",
          "--out-dir", "wb", "--name", "b")
    _main(monkeypatch, "runs", "baseline", "save", "main", "ci")
    capsys.readouterr()

    monkeypatch.setenv("DOKIMI_RUN_ID", "r2")
    with pytest.raises(SystemExit) as exit_:
        _main(monkeypatch, "baseline", "compare", "--baseline", "baseline:main", "--eval", "runs/b/eval.v1.json")

    assert exit_.value.code == 2
    err = capsys.readouterr().err
    assert "has 2 eval artifacts" in err
    assert "/runs/a/eval.v1.json" in err and "/runs/b/eval.v1.json" in err


@pytest.mark.parametrize("argv, out_dir", [((), "runs/x"), (("--name", "n"), "runs/n/work")])
def test_an_out_dir_in_this_runs_own_directory_is_refused(offline, monkeypatch, capsys, argv, out_dir):
    """The run directory this run is about to make counts too: the pipeline's tree would land beside its run.json."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "x")
    with pytest.raises(SystemExit) as exit_:
        _benchmark(monkeypatch, "run", "--library", "first", "--questions-from", "q.json", "--out-dir", out_dir, *argv)

    assert exit_.value.code == 2
    assert "is in a run directory" in capsys.readouterr().err
    assert not (offline / "runs").exists()


def test_a_library_named_twice_in_a_batch_runs_once(offline, monkeypatch):
    """docs/run-directories.md: "a library named twice in --libraries runs once": one plan cell per id, and
    a batch whose libraries all ran is complete."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "twice")
    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "_read_question_inputs", lambda self: None)
    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "_questions_step",
                        lambda self, personas, reused, results: (list(TWO), False))
    _benchmark(monkeypatch, "batch", "--libraries", "first, FIRST,second,first", "--out-dir", "work")

    record, plan, result = _ended(offline / "runs" / "twice")
    assert [(c["task"], c["arm"]) for c in plan["cells"]] == [
        ("first", "baseline"), ("first", "docs"), ("second", "baseline"), ("second", "docs")]
    assert plan["budget"] == {"cells": 4} and record["status"] == "complete"


def test_an_input_the_pipeline_refuses_ends_the_run_failed(offline, monkeypatch, capsys):
    """docs/run-directories.md: "An input the pipeline refuses only once it runs (a cached question set it cannot read ...) exits 2, and the run ends
    `failed` with that error"."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "empty")
    (offline / "work" / "questions").mkdir(parents=True)
    (offline / "work" / "questions" / "lib.json").write_text("{", encoding="utf-8")  # a cached set, unreadable
    with pytest.raises(SystemExit) as exit_:
        _evaluate(monkeypatch)

    assert exit_.value.code == 2
    record, _, result = _ended(offline / "runs" / "empty")
    assert (record["status"], record["stop"]["reason"]) == ("failed", "error")
    assert "InputError" in record["stop"]["detail"]
    assert {c["status"] for c in result["cells"]} == {"infra_error"}


@pytest.mark.parametrize("product", ["", "  "])
def test_a_blank_product_is_refused_before_the_run(offline, monkeypatch, capsys, product):
    """A blank --product exits 2, as on main, and neither the output directory nor a run directory is made."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "blank")
    with pytest.raises(SystemExit) as exit_:
        _main(monkeypatch, "evaluate", "--product", product, "--description", "d", "--out-dir", "work")

    assert exit_.value.code == 2
    assert "--product must not be empty" in capsys.readouterr().err
    assert not (offline / "work").exists() and not (offline / "runs").exists()


@pytest.mark.parametrize("sub", ["eval", "reports"])
def test_an_out_dir_whose_pipeline_subdirectory_is_a_run_is_refused(offline, monkeypatch, capsys, sub):
    """The pipeline writes <out-dir>/eval/<key>.json and <out-dir>/reports/<key>.md: a run directory there would
    get the pipeline's files among its own, so the --out-dir is refused (exit 2) before the run, and the run
    there is left as it was."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "first")
    monkeypatch.setenv("DOKIMI_RUNS_DIR", str(offline / "work"))  # the run directory work/<sub>
    _evaluate(monkeypatch, "--out-dir", "elsewhere", "--name", sub)
    before = sorted(p.name for p in (offline / "work" / sub).iterdir())
    monkeypatch.setenv("DOKIMI_RUNS_DIR", str(offline / "runs"))
    monkeypatch.setenv("DOKIMI_RUN_ID", "trial")
    capsys.readouterr()

    with pytest.raises(SystemExit) as exit_:
        _evaluate(monkeypatch)  # --out-dir work

    assert exit_.value.code == 2
    assert "is in a run directory" in capsys.readouterr().err
    assert not (offline / "runs").exists()
    assert sorted(p.name for p in (offline / "work" / sub).iterdir()) == before


def test_a_batch_of_two_libraries_with_one_directory_name_is_refused(offline, monkeypatch, capsys):
    """`foo+bar` and `foo-bar` would both write to foo-bar/ of the run directory, one over the other: the batch is
    refused (exit 2) before a run directory opens."""
    (offline / "clash.yaml").write_text("products:\n  foo+bar:\n    name: A\n    description: d\n"
                                        "  foo-bar:\n    name: B\n    description: d\n", encoding="utf-8")
    monkeypatch.setenv("DOKIMI_RUN_ID", "clash")
    with pytest.raises(SystemExit) as exit_:
        _main(monkeypatch, "benchmark", "batch", "--registry", "clash.yaml", "--libraries", "foo+bar,foo-bar",
              "--out-dir", "work")

    assert exit_.value.code == 2
    assert "'foo+bar' and 'foo-bar' would share the directory foo-bar/" in capsys.readouterr().err
    assert not (offline / "runs").exists() and not (offline / "work").exists()


@pytest.mark.parametrize("command", ["evaluate", "benchmark"])
def test_one_model_on_two_providers_is_two_plans(offline, monkeypatch, command):
    """The plan's model carries its provider, as its judge does: the same model through two providers
    gets other cell ids and another plan."""
    plans = []
    for provider in ("anthropic", "openai"):
        monkeypatch.setenv("DOKIMI_RUN_ID", provider)
        if command == "evaluate":
            _evaluate(monkeypatch, "--out-dir", provider, "--model", f"{provider}/m-1")
        else:
            _benchmark(monkeypatch, "run", "--library", "first", "--questions-from", "q.json", "--out-dir", provider,
                       "--model", f"{provider}/m-1")
        _, plan, result = _ended(offline / "runs" / provider)
        assert plan["models"] == [f"{provider}/m-1"]
        assert {c["model"] for c in result["cells"]} == {f"{provider}/m-1"}
        plans.append(plan)
    assert {c["cell_id"] for c in plans[0]["cells"]}.isdisjoint(c["cell_id"] for c in plans[1]["cells"])


def test_the_context7_library_given_is_the_plans_subject(offline, monkeypatch):
    """`evaluate --context7-id`: the library the run retrieves from is its subject, so two libraries are two
    plans, and a run without the flag keeps the bare source."""
    subjects, digests = [], set()
    for name, extra in (("a", ("--context7-id", "/docs/a")), ("b", ("--context7-id", "/docs/b")), ("none", ())):
        monkeypatch.setenv("DOKIMI_RUN_ID", f"lib-{name}")
        _evaluate(monkeypatch, "--out-dir", name, *extra)
        _, plan, result = _ended(offline / "runs" / f"lib-{name}")
        subjects.append([s["id"] for s in plan["subjects"]])
        digests.add(result["plan_digest"])
    assert subjects == [["context7;id=/docs/a"], ["context7;id=/docs/b"], ["context7"]]
    assert len(digests) == 3


@pytest.mark.parametrize("source, takes_registry_id", [
    ("context7", True), ("mcp:http=http://127.0.0.1:9/x", True), ("mcp:http=http://127.0.0.1:9/x;id=/own", False),
    ("local:docs", False)])
def test_the_registry_library_a_benchmark_retrieves_from_is_the_plans_subject(offline, monkeypatch, source,
                                                                               takes_registry_id):
    """`benchmark run`: two registries that differ only in context7_id are two plans where the source retrieves
    with that id, and one plan where it does not (its own `;id=`, a local path)."""
    (offline / "docs").mkdir()
    (offline / "docs" / "a.md").write_text("# A\n", encoding="utf-8")
    subjects, digests = [], set()
    for lib in ("a", "b"):
        (offline / f"r{lib}.yaml").write_text(
            f"products:\n  first:\n    name: First\n    description: d\n    context7_id: /docs/{lib}\n", encoding="utf-8")
        monkeypatch.setenv("DOKIMI_RUN_ID", f"bench-{lib}")
        _main(monkeypatch, "benchmark", "run", "--registry", f"r{lib}.yaml", "--library", "first", "--questions-from",
              "q.json", "--out-dir", lib, "--doc-source", source)
        _, plan, result = _ended(offline / "runs" / f"bench-{lib}")
        subjects.append([s["id"] for s in plan["subjects"]])
        digests.add(result["plan_digest"])
    want = [[f"{source};id=/docs/{lib}"] for lib in "ab"] if takes_registry_id else [[source], [source]]
    assert (subjects, len(digests)) == (want, 2 if takes_registry_id else 1)


@pytest.mark.parametrize("command", ["evaluate", "benchmark"])
def test_the_run_keeps_what_its_pipeline_wrote_not_a_later_writers_file(offline, monkeypatch, command):
    """Another process writing the same output directory replaces the eval after this run's pipeline returned,
    before the copy: the run directory keeps the eval this run wrote, whose scores its cells record."""
    from dokimi.commands import pipeline_run

    keep = pipeline_run.PipelineRun._keep
    ours = []

    def another_writer_first(self, cell):
        for kind, src, _ in cell.written():
            if kind == "eval":
                ours.append(src.read_bytes())
                src.write_text('{"theirs": true}', encoding="utf-8")
        keep(self, cell)

    monkeypatch.setattr(pipeline_run.PipelineRun, "_keep", another_writer_first)
    monkeypatch.setenv("DOKIMI_RUN_ID", "ours")
    if command == "evaluate":
        _evaluate(monkeypatch)
    else:
        _benchmark(monkeypatch, "run", "--library", "first", "--questions-from", "q.json", "--out-dir", "work")

    kept = offline / "runs" / "ours" / "eval.v1.json"
    assert len(ours) == 1 and kept.read_bytes() == ours[0]
    assert load_artifact("eval", kept)["run_id"] == "ours"


def test_a_copy_that_fails_does_not_skip_the_files_after_it(offline, monkeypatch, capsys):
    """The questions copy fails (a full disk, say): the run still keeps and lists its eval, and the warning names
    the file it could not copy."""
    from dokimi.commands import pipeline_run

    copy = pipeline_run.PipelineCell.copy

    def questions_fail(self, src, dest):
        if dest.name == "questions.v2.json":
            raise OSError(28, "No space left on device")
        copy(self, src, dest)

    monkeypatch.setattr(pipeline_run.PipelineCell, "copy", questions_fail)
    monkeypatch.setenv("DOKIMI_RUN_ID", "full")
    _evaluate(monkeypatch)

    run_dir = offline / "runs" / "full"
    record, _, _ = _ended(run_dir)
    assert "questions.v2.json" not in _listed(record)
    assert _listed(record)["eval.v1.json"] == "eval" and (run_dir / "eval.v1.json").is_file()
    assert "cannot copy questions.v2.json into the run directory" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["evaluate", "benchmark"])
def test_an_eval_another_run_wrote_before_the_pipeline_returned_is_not_kept(offline, monkeypatch, capsys, command):
    """Another run writes its eval to the same path between this run's write and the pipeline's return: the file
    holds the other run's id, so the run directory keeps no eval rather than the other run's, and says why."""
    from dokimi.commands import pipeline_run

    returned = pipeline_run.PipelineCell.returned

    def another_run_first(self, results):
        for kind, src, _ in self.written():
            if kind == "eval":
                src.write_text(json.dumps({**json.loads(src.read_text(encoding="utf-8")), "run_id": "other"}),
                               encoding="utf-8")
        returned(self, results)

    monkeypatch.setattr(pipeline_run.PipelineCell, "returned", another_run_first)
    monkeypatch.setenv("DOKIMI_RUN_ID", "ours")
    if command == "evaluate":
        _evaluate(monkeypatch)
    else:
        _benchmark(monkeypatch, "run", "--library", "first", "--questions-from", "q.json", "--out-dir", "work")

    record, _, _ = _ended(offline / "runs" / "ours")
    assert "eval.v1.json" not in _listed(record) and not (offline / "runs" / "ours" / "eval.v1.json").exists()
    assert "answers.v1.json" in _listed(record)
    assert "holds run other's file, not this run's" in capsys.readouterr().err


def test_an_eval_nested_too_deep_to_parse_does_not_lose_the_finished_run(offline, monkeypatch):
    """An eval file nested deeper than the JSON parser recurses is read as one with no run id: the run still
    ends complete and keeps its report, instead of a RecursionError turning a finished pipeline into exit 1."""
    from dokimi.commands import pipeline_run

    returned = pipeline_run.PipelineCell.returned

    def deep_eval(self, results):
        for kind, src, _ in self.written():
            if kind == "eval":
                src.write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")
        returned(self, results)

    monkeypatch.setattr(pipeline_run.PipelineCell, "returned", deep_eval)
    monkeypatch.setenv("DOKIMI_RUN_ID", "deep")
    _evaluate(monkeypatch)

    record, _, _ = _ended(offline / "runs" / "deep")
    assert record["status"] == "complete"
    report = (offline / "runs" / "deep" / "report.md").read_bytes()
    assert report == (offline / "work" / "reports" / "lib.md").read_bytes()


@pytest.mark.parametrize("key", ["run.json", "plan.v1.json", "result.v1.json", "run.json.rejected"])
def test_a_batch_library_named_as_a_file_of_the_run_is_refused(offline, monkeypatch, capsys, key):
    """A library key `run.json` would make the directory run.json/ where the run writes its record: the batch is
    refused (exit 2) before a run directory opens or a model is called."""
    (offline / "own.yaml").write_text(f"products:\n  {key}:\n    name: A\n    description: d\n", encoding="utf-8")
    monkeypatch.setenv("DOKIMI_RUN_ID", "own")
    with pytest.raises(SystemExit) as exit_:
        _main(monkeypatch, "benchmark", "batch", "--registry", "own.yaml", "--libraries", key, "--out-dir", "work")

    assert exit_.value.code == 2
    assert f"target {key!r} would make the directory {key}/ in the place of" in capsys.readouterr().err
    assert not (offline / "runs").exists() and not (offline / "work").exists()


@pytest.mark.parametrize("key", [".", ".."])
def test_a_batch_library_key_of_dot_segments_is_refused(offline, monkeypatch, capsys, key):
    """A library key `..` would copy its files to the runs root, outside its run directory: the batch is refused
    (exit 2) before a run directory opens or a model is called."""
    (offline / "dots.yaml").write_text(f"products:\n  '{key}':\n    name: A\n    description: d\n", encoding="utf-8")
    monkeypatch.setenv("DOKIMI_RUN_ID", "dots")
    with pytest.raises(SystemExit) as exit_:
        _main(monkeypatch, "benchmark", "batch", "--registry", "dots.yaml", "--libraries", key, "--out-dir", "work")

    assert exit_.value.code == 2
    assert f"target {key!r} would write to {key}/, which is not a directory of the run's own" in capsys.readouterr().err
    assert not (offline / "runs").exists() and not (offline / "work").exists()


@pytest.mark.parametrize("listed", ["../outside.json", "ABSOLUTE"])
def test_baseline_reads_no_listed_eval_out_of_its_run_directory(offline, monkeypatch, capsys, listed):
    """A run.json that lists its eval at `..` or an absolute path (an edited or foreign record) is no say: with
    no eval of the run's id under the runs root, `baseline:NAME` refuses (exit 2) instead of comparing against
    that file, which carries another run's scores."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "r1")
    _evaluate(monkeypatch)
    run_dir = offline / "runs" / "r1"
    outside = offline / "runs" / "outside.json"
    eval_ = json.loads((run_dir / "eval.v1.json").read_text(encoding="utf-8"))
    outside.write_text(json.dumps({**eval_, "run_id": "other"}), encoding="utf-8")
    (run_dir / "eval.v1.json").unlink()
    record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    for artifact in record["artifacts"]:
        if artifact["kind"] == "eval":
            artifact["path"] = str(outside) if listed == "ABSOLUTE" else listed
    (run_dir / "run.json").write_text(json.dumps(record), encoding="utf-8")
    _main(monkeypatch, "runs", "baseline", "save", "main", "r1")
    capsys.readouterr()

    monkeypatch.setenv("DOKIMI_RUN_ID", "r2")
    with pytest.raises(SystemExit) as exit_:
        _main(monkeypatch, "baseline", "compare", "--baseline", "baseline:main", "--eval", "work/eval/lib.json")

    assert exit_.value.code == 2
    assert "points to run r1, and no eval artifact under the runs root" in capsys.readouterr().err


def test_benchmark_run_checks_its_doc_source_before_the_run_directory_makes_it(offline, monkeypatch, capsys):
    """`--doc-source local:<runs root>/<name>` names the run directory about to open: the missing source is refused
    (exit 2), as on main, before the run directory would make it exist."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "src")
    with pytest.raises(SystemExit) as exit_:
        _benchmark(monkeypatch, "run", "--library", "first", "--questions-from", "q.json", "--out-dir", "work",
                   "--name", "nightly", "--doc-source", "local:runs/nightly")

    assert exit_.value.code == 2
    assert "doc source path does not exist: local:runs/nightly" in capsys.readouterr().err
    assert not (offline / "runs").exists() and not (offline / "work").exists()


@pytest.mark.parametrize("source", ["runs/nightly", "runs/nightly/docs", "runs", "elsewhere"])
def test_benchmark_batch_refuses_a_missing_doc_source_in_its_run_directory(offline, monkeypatch, capsys, source):
    """In a batch, a library whose missing source is at, in or holds the run directory refuses the batch (exit 2)
    before the run directory opens, which would make the source exist for the next run; one missing elsewhere
    fails that library alone, unrun, and the batch goes on with the next library."""
    (offline / "src.yaml").write_text("products:\n  first:\n    name: First\n    description: d\n"
                                      f"    doc_sources: ['local:{source}']\n"
                                      "  second:\n    name: Second\n    description: d\n", encoding="utf-8")
    monkeypatch.setenv("DOKIMI_RUN_ID", "src")
    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "_read_question_inputs", lambda self: None)
    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "_questions_step",
                        lambda self, personas, reused, results: (list(TWO), False))
    with pytest.raises(SystemExit) as exit_:
        _main(monkeypatch, "benchmark", "batch", "--registry", "src.yaml", "--out-dir", "work", "--name", "nightly")

    assert f"doc source path does not exist: local:{source}" in capsys.readouterr().err
    assert not (offline / "work" / "first_final").exists()
    if source != "elsewhere":
        assert exit_.value.code == 2
        assert not (offline / "runs").exists() and not (offline / "work").exists()
        return
    assert exit_.value.code == 1
    _, plan, result = _ended(offline / "runs" / "nightly")
    task = {c["cell_id"]: c["task"] for c in plan["cells"]}
    status = {(task[c["cell_id"]], c["status"]) for c in result["cells"]}
    assert status == {("first", "infra_error"), ("second", "inconclusive")}
    assert (offline / "work" / "second_final").is_dir()


@pytest.mark.parametrize("source", ["null", "2026-12-11"])
def test_a_batch_library_with_a_blank_doc_source_fails_alone(offline, monkeypatch, capsys, source):
    """The registry takes `doc_sources: [null]` or a YAML date as given: that library fails alone, its key named,
    and the batch runs the next one (the plan names no blank subject and hashes the date, so it is not refused)."""
    (offline / "blank.yaml").write_text("products:\n  first:\n    name: First\n    description: d\n"
                                        f"    doc_sources: [{source}]\n"
                                        "  second:\n    name: Second\n    description: d\n", encoding="utf-8")
    monkeypatch.setenv("DOKIMI_RUN_ID", "blank")
    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "_read_question_inputs", lambda self: None)
    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "_questions_step",
                        lambda self, personas, reused, results: (list(TWO), False))
    with pytest.raises(SystemExit) as exit_:
        _main(monkeypatch, "benchmark", "batch", "--registry", "blank.yaml", "--out-dir", "work")

    assert exit_.value.code == 1
    _, plan, result = _ended(offline / "runs" / "blank")
    task = {c["cell_id"]: c["task"] for c in plan["cells"]}
    assert {(task[c["cell_id"]], c["status"]) for c in result["cells"]} == {
        ("first", "infra_error"), ("second", "inconclusive")}
    assert [s["id"] for s in plan["subjects"]] == ["context7"]
    assert "library 'first' has a blank doc source" in capsys.readouterr().err


@pytest.mark.parametrize("golden", [False, True])
@pytest.mark.parametrize("command", ["evaluate", "benchmark"])
def test_an_edited_questions_file_is_another_suite_hash(offline, monkeypatch, command, golden):
    """plan.v1's suite hash is a "digest of the suite's task/question content": editing a question in q.json, or
    in the golden set of --questions-root, between two runs changes it; the same file gives the same hash."""
    key = "lib" if command == "evaluate" else "first"
    questions = offline / "g" / f"{key}_golden.json" if golden else offline / "q.json"
    questions.parent.mkdir(exist_ok=True)
    given = ("--questions-root", "g") if golden else (("--questions", "q.json") if command == "evaluate"
                                                     else ("--questions-from", "q.json"))
    hashes = []
    for run, question in (("one", "How do I parallelize a loop?"), ("two", "How do I parallelize a loop?"),
                          ("three", "How do I reduce a loop?")):
        questions.write_text(json.dumps({"product": key, "questions": [{**TWO[0], "question": question}, TWO[1]]}),
                             encoding="utf-8")
        monkeypatch.setenv("DOKIMI_RUN_ID", run)
        if command == "evaluate":
            _main(monkeypatch, "evaluate", "--product", "lib", "--description", "d", "--out-dir", run, *given)
        else:
            _benchmark(monkeypatch, "run", "--library", "first", "--out-dir", run, *given)
        suite = _ended(offline / "runs" / run)[1]["suites"][0]
        hashes.append(suite["hash"])
    assert hashes[0] == hashes[1] != hashes[2]
    assert suite["reasons"] == [f"questions from {Path(given[1]) / questions.name if golden else given[1]}"]


def test_baseline_reads_no_listed_eval_of_its_id_out_of_its_run_directory(offline, monkeypatch, capsys):
    """The --out-dir copy under the runs root carries the run's own id: a run.json that lists it by `..` does not
    pick it over the run's own copy; with two evals of the id, `baseline:NAME` exits 2 and names them."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "r1")
    _evaluate(monkeypatch, "--out-dir", "runs/work")
    run_dir = offline / "runs" / "r1"
    record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    for artifact in record["artifacts"]:
        if artifact["kind"] == "eval":
            artifact["path"] = "../work/eval/lib.json"
    (run_dir / "run.json").write_text(json.dumps(record), encoding="utf-8")
    _main(monkeypatch, "runs", "baseline", "save", "main", "r1")
    capsys.readouterr()

    monkeypatch.setenv("DOKIMI_RUN_ID", "r2")
    with pytest.raises(SystemExit) as exit_:
        _main(monkeypatch, "baseline", "compare", "--baseline", "baseline:main", "--eval", "runs/r1/eval.v1.json")

    assert exit_.value.code == 2
    assert "which has 2 eval artifacts under the runs root" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["evaluate", "run", "reps", "batch", "force"])
def test_a_cached_question_set_is_the_suite_the_run_answers(offline, monkeypatch, capsys, command):
    """A run whose output directory holds an earlier run's questions/<key>.json answers that file in place of the
    golden set while it is that set (EvaluationPipeline._questions_step, unless --force): the suite's reason names
    it. One that differs from the golden set is refused (#687); with --force the run answers the golden set, whose
    suite it is."""
    key = "lib" if command == "evaluate" else "first"
    out = {"reps": "work_run1", "batch": f"work/{key}_final"}.get(command, "work")
    cached = offline / out / "questions" / f"{key}.json"
    cached.parent.mkdir(parents=True)
    (offline / "g").mkdir()
    (offline / "g" / f"{key}_golden.json").write_text(json.dumps({"product": key, "questions": list(TWO)}),
                                                     encoding="utf-8")
    hashes = []
    for run, question in (("one", "How do I parallelize a loop?"), ("two", "How do I parallelize a loop?"),
                          ("three", "How do I reduce a loop?")):
        cached.write_text(json.dumps({"product": key, "questions": [{**TWO[0], "question": question}, TWO[1]]}),
                          encoding="utf-8")
        monkeypatch.setenv("DOKIMI_RUN_ID", run)
        if command == "evaluate":
            argv = ("evaluate", "--product", "lib", "--description", "d", "--out-dir", "work", "--questions-root", "g")
        else:
            argv = ("benchmark", "batch" if command == "batch" else "run", "--registry", "products.yaml",
                    *(("--libraries", key) if command == "batch" else ("--library", key)), "--out-dir", "work",
                    "--questions-root", "g", *{"reps": ("--reps", "2"), "force": ("--force",)}.get(command, ()))
        if run == "three" and command != "force":
            with pytest.raises(SystemExit) as exit_:
                _main(monkeypatch, *argv)
            assert exit_.value.code == (1 if command == "batch" else 2)  # a batch goes on to its next library
            assert "differs from the golden set" in capsys.readouterr().err
            break
        _main(monkeypatch, *argv)
        suite = _ended(offline / "runs" / run)[1]["suites"][0]
        hashes.append(suite["hash"])
    if command == "force":
        assert hashes[0] == hashes[1] == hashes[2]
        assert suite["reasons"] == [f"questions from {Path('g') / f'{key}_golden.json'}"]
    else:
        assert hashes[0] == hashes[1]
        assert suite["reasons"] == [f"questions from {Path(out) / 'questions' / f'{key}.json'}"]
