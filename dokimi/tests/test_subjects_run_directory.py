# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`subjects run` writes a run directory (#94 R2, R-4; docs/run-directories.md)."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

import dokimi.eval.arm_runner as arm_runner_mod
from tests.cli_refusal import refusal

from dokimi import cli
from dokimi.artifacts import load_artifact
from dokimi.runner.plan import completeness
from dokimi.runs.rundir import open_run
from dokimi.subjects import load_subject
from dokimi.runs.arms_plan import record_matrix
from dokimi.subjects.run_plan import Work, record_work, subject_plan

PRODUCTS = ("oneTBB", "oneDPL")


@pytest.fixture
def subject(tmp_path, monkeypatch) -> Path:
    """A doc-source subject over two products, answered by a fake model; cwd is ``tmp_path``."""
    def fake_call(prompt, model, provider="openai", api_key=None, system=None, **kw):
        return "use parallel_for", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", fake_call)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    (tmp_path / "docs.md").write_text("# oneTBB\nUse parallel_for for loops.\n", encoding="utf-8")
    (tmp_path / "q.json").write_text(json.dumps([{"id": "q1", "question": "What API runs loops?"}]),
                                     encoding="utf-8")
    descriptor = tmp_path / "subject.toml"
    descriptor.write_text(f"""
[subject]
id = "docs-subject"
kind = "doc-source"
ref = "local:docs.md"

[suite]
products = {json.dumps(list(PRODUCTS))}
questions = ["q.json"]

[[matrix.cells]]
id = "cell-a"
model = "m"
provider = "openai"
harness = "arms-runner"
plugins = []
""".strip(), encoding="utf-8")
    return descriptor


def _run(monkeypatch, *argv: str) -> None:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    cli.main()


def _result(run_dir: Path) -> tuple[dict, dict]:
    plan = load_artifact("plan", run_dir / "plan.v1.json")
    return plan, load_artifact("result", run_dir / "result.v1.json")


def test_each_run_gets_its_own_directory_under_the_runs_root(subject, tmp_path, monkeypatch):
    """docs/run-directories.md: "Under the runs root ... in a directory named by ... its run_id"; "A run
    never writes into another run's directory"."""
    for run_id in ("run-a", "run-b"):
        monkeypatch.setenv("DOKIMI_RUN_ID", run_id)
        _run(monkeypatch, "subjects", "run", str(subject))

    assert sorted(p.name for p in (tmp_path / "results").iterdir()) == ["run-a", "run-b"]
    record = load_artifact("run", tmp_path / "results" / "run-a" / "run.json")
    assert (record["run_id"], record["status"], record["stop"]) == ("run-a", "complete", None)
    assert {(a["kind"], a["path"]) for a in record["artifacts"]} == {
        ("plan", "plan.v1.json"), ("result", "result.v1.json"),
        ("subject_scorecard", "subject_scorecard.v2.json"),
        *(("matrix_rollup", f"{p}/matrix-rollup.json") for p in PRODUCTS),
        *(("arms", f"{p}/cells/cell-a.json") for p in PRODUCTS),
    }
    scorecard = load_artifact("subject_scorecard", tmp_path / "results" / "run-a" / "subject_scorecard.v2.json")
    assert scorecard["run_id"] == "run-a"

    monkeypatch.setenv("DOKIMI_RUN_ID", "run-a")  # a second command with the same id is refused
    with refusal() as out:
        _run(monkeypatch, "subjects", "run", str(subject))
    assert out.code == 2 and "already exists" in out.err
    assert load_artifact("run", tmp_path / "results" / "run-a" / "run.json") == record


def test_a_finished_run_measures_every_planned_cell(subject, tmp_path, monkeypatch):
    """docs/run-directories.md: "finishes with every planned cell measured | complete"; an awareness arm
    has no verdict, so a cell that answered is inconclusive."""
    _run(monkeypatch, "subjects", "run", str(subject), "--out-dir", "out")

    plan, result = _result(tmp_path / "out")
    assert {(c["arm"], c["task"]) for c in plan["cells"]} == {
        (f"cell-a/{arm}", p) for arm in ("baseline", "docs") for p in PRODUCTS}
    assert [c["status"] for c in result["cells"]] == ["inconclusive"] * 4
    assert result["cells"][0]["detail"].startswith("1 of 1 questions answered")
    assert completeness(plan, result).complete


def test_a_stopped_run_leaves_run_json_incomplete_and_a_result(subject, tmp_path, monkeypatch):
    """docs/run-directories.md: "gets Ctrl-C (KeyboardInterrupt) | incomplete | interrupted | the cells
    left are not_run"."""
    import dokimi.commands.arms

    real = dokimi.commands.arms.run_matrix

    def stop_at_the_second_product(config, **kw):
        if config.product == PRODUCTS[1]:
            raise KeyboardInterrupt
        real(config, **kw)

    monkeypatch.setattr(dokimi.commands.arms, "run_matrix", stop_at_the_second_product)
    with pytest.raises(KeyboardInterrupt):
        _run(monkeypatch, "subjects", "run", str(subject), "--out-dir", "out")

    record = load_artifact("run", tmp_path / "out" / "run.json")
    assert (record["status"], record["stop"]["reason"]) == ("incomplete", "interrupted")
    plan, result = _result(tmp_path / "out")
    by_product = {p: [r["status"] for c, r in zip(plan["cells"], result["cells"], strict=True) if c["task"] == p]
                  for p in PRODUCTS}
    assert by_product == {PRODUCTS[0]: ["inconclusive"] * 2, PRODUCTS[1]: ["not_run"] * 2}
    assert result["cells"][-1]["detail"] == "the run stopped before this cell (interrupted)"
    assert not (tmp_path / "out" / "subject_scorecard.v2.json").exists()

def test_a_judged_runs_plan_names_its_judge_and_has_its_own_digest(subject, tmp_path, monkeypatch):
    """A --judge run graded by a judge must not share the plan digest of an unjudged run."""
    import dokimi.commands.arms
    from dokimi.runner.plan import plan_digest

    def stop(config, **kw):
        raise KeyboardInterrupt

    monkeypatch.setattr(dokimi.commands.arms, "run_matrix", stop)
    for out_dir, judge in (("plain", ()), ("judged", ("--judge", "--judge-provider", "openai", "--judge-model", "jm"))):
        with pytest.raises(KeyboardInterrupt):
            _run(monkeypatch, "subjects", "run", str(subject), "--out-dir", out_dir, *judge)

    plain, judged = (load_artifact("plan", tmp_path / d / "plan.v1.json") for d in ("plain", "judged"))
    assert (plain["grader"]["id"], judged["grader"]["id"]) == ("unjudged", "judge:openai/jm")
    assert plan_digest(plain) != plan_digest(judged)


def test_a_stop_inside_a_products_matrix_keeps_the_cells_saved_before_it(subject, tmp_path, monkeypatch):
    """docs/run-directories.md: a stop leaves "the cells left" not_run, so a matrix cell saved before it
    keeps its status and stays listed."""
    subject.write_text(subject.read_text(encoding="utf-8") + """
[[matrix.cells]]
id = "cell-b"
model = "m-b"
provider = "openai"
harness = "arms-runner"
plugins = []
""", encoding="utf-8")

    def fake_call(prompt, model, provider="openai", api_key=None, system=None, **kw):
        if model == "m-b":
            raise KeyboardInterrupt
        return "use parallel_for", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", fake_call)
    with pytest.raises(KeyboardInterrupt):
        _run(monkeypatch, "subjects", "run", str(subject), "--out-dir", "out")

    plan, result = _result(tmp_path / "out")
    statuses = {(c["arm"], c["task"]): r["status"] for c, r in zip(plan["cells"], result["cells"], strict=True)}
    assert {k for k, v in statuses.items() if v != "not_run"} == {
        ("cell-a/baseline", PRODUCTS[0]), ("cell-a/docs", PRODUCTS[0])}
    assert statuses[("cell-a/docs", PRODUCTS[0])] == "inconclusive"
    listed = {a["path"] for a in load_artifact("run", tmp_path / "out" / "run.json")["artifacts"]}
    assert f"{PRODUCTS[0]}/cells/cell-a.json" in listed


def test_runs_list_show_and_rm_treat_the_directory_as_one_run(subject, tmp_path, monkeypatch, capsys):
    """docs/run-directories.md: artifacts "carry the run's envelope like any artifact, so runs list groups
    them, with run.json, as one run"."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-a")
    _run(monkeypatch, "subjects", "run", str(subject))
    capsys.readouterr()
    run_dir = tmp_path / "results" / "run-a"
    written = sorted(p.relative_to(tmp_path / "results").as_posix() for p in run_dir.rglob("*.json")
                     if p.name != "matrix.cells.json")

    _run(monkeypatch, "runs", "list", "--json")
    runs = json.loads(capsys.readouterr().out)["data"]["runs"]
    assert [r["run_id"] for r in runs] == ["run-a"]
    _run(monkeypatch, "runs", "show", "run-a", "--json")
    shown = json.loads(capsys.readouterr().out)["data"]
    assert sorted(a["path"] for a in shown["artifacts"]) == written
    _run(monkeypatch, "runs", "rm", "run-a")

    assert sorted(p.name for p in run_dir.rglob("*.json")) == ["matrix.cells.json"]


def test_out_still_writes_the_scorecard_and_report_there(subject, tmp_path, monkeypatch):
    """docs/run-directories.md (R-0): "--out FILE is unchanged: the primary artifact also goes to FILE"."""
    _run(monkeypatch, "subjects", "run", str(subject), "--out-dir", "out", "--out", "card.json")

    assert json.loads((tmp_path / "card.json").read_text(encoding="utf-8")) == json.loads(
        (tmp_path / "out" / "subject_scorecard.v2.json").read_text(encoding="utf-8"))
    assert (tmp_path / "card.md").read_text(encoding="utf-8") == (
        tmp_path / "out" / "subject_scorecard.v2.md").read_text(encoding="utf-8")


def test_an_unwritable_out_exits_2_and_the_run_stays_complete(subject, tmp_path, monkeypatch):
    """docs/run-directories.md: "--out FILE ... also write the scorecard" there; the copy is outside the run,
    so a refused one does not change how the run ended."""
    (tmp_path / "blk").write_text("x", encoding="utf-8")

    with refusal() as out:
        _run(monkeypatch, "subjects", "run", str(subject), "--out-dir", "out", "--out", "blk/card.json")

    assert out.code == 2 and "cannot write blk/card.json" in out.err
    record = load_artifact("run", tmp_path / "out" / "run.json")
    assert (record["status"], record["stop"]) == ("complete", None)
    assert (tmp_path / "out" / "subject_scorecard.v2.json").is_file()


@pytest.mark.parametrize("argv, copy", [
    (("--out-dir", "out", "--out", "out/run.json"), "out/run.json"),  # the run's own directory
    (("--out-dir", "out", "--out-md", "x/../out/result.v1.json"), "x/../out/result.v1.json"),
    (("--out", "results/run-new/plan.v1.json"), "results/run-new/plan.v1.json"),  # the default one
    (("--out-dir", "out", "--out", "results/run-a/plan.v1.json"), "results/run-a/plan.v1.json"),  # an earlier run
])
def test_a_copy_into_a_run_directory_is_refused_before_any_cell_runs(subject, tmp_path, monkeypatch, argv, copy):
    """docs/run-directories.md: "A run never writes into another run's directory"; --out is a copy outside
    the run, so it must not replace a run's run.json, plan or result."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-a")
    _run(monkeypatch, "subjects", "run", str(subject))
    earlier = sorted((p.as_posix(), p.read_bytes()) for p in (tmp_path / "results").rglob("*") if p.is_file())
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-new")
    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", lambda *a, **k: pytest.fail("a cell ran"))

    with refusal() as out:
        _run(monkeypatch, "subjects", "run", str(subject), *argv)

    assert out.code == 2 and f"{copy} is in a run directory" in out.err
    assert not (tmp_path / "out").exists() and not (tmp_path / "results" / "run-new").exists()
    assert sorted((p.as_posix(), p.read_bytes()) for p in (tmp_path / "results").rglob("*") if p.is_file()) == earlier


def test_an_empty_out_dir_refuses_a_copy_over_the_run_json_in_the_cwd(subject, tmp_path, monkeypatch):
    """--out-dir "" opens the run in the cwd, so --out run.json there would replace the run's own run.json."""
    subject.write_text(subject.read_text(encoding="utf-8").replace(
        '"local:docs.md"', json.dumps(f"local:{(tmp_path / 'docs.md').as_posix()}")).replace(
        '["q.json"]', json.dumps([(tmp_path / "q.json").as_posix()])), encoding="utf-8")
    (tmp_path / "cwd").mkdir()
    monkeypatch.chdir(tmp_path / "cwd")
    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", lambda *a, **k: pytest.fail("a cell ran"))

    with refusal() as out:
        _run(monkeypatch, "subjects", "run", str(subject), "--out-dir", "", "--out", "run.json")

    assert out.code == 2 and "run.json is in a run directory" in out.err
    assert list((tmp_path / "cwd").iterdir()) == []


def test_a_non_empty_out_dir_is_refused_before_any_cell_runs(subject, tmp_path, monkeypatch):
    """docs/run-directories.md: "The directory must not exist yet, or be empty"."""
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "mine.txt").write_text("mine", encoding="utf-8")
    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", lambda *a, **k: pytest.fail("a cell ran"))

    with refusal() as out:
        _run(monkeypatch, "subjects", "run", str(subject), "--out-dir", "out")

    assert out.code == 2 and "already exists" in out.err
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["mine.txt"]


@pytest.mark.parametrize("product", ["result.v1.json", "run.json", "plan.v1.json", "subject_scorecard.v2.md", "work",
                                     "RESULT.v1.json", "Work"])  # one file on a case-insensitive filesystem
def test_a_product_named_like_a_runs_own_file_is_refused_before_the_run(subject, tmp_path, monkeypatch, product):
    """A product's directory sits next to the run's own files: result.v1.json as a directory left run.json running."""
    subject.write_text(subject.read_text(encoding="utf-8").replace('"oneDPL"', json.dumps(product)), encoding="utf-8")
    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", lambda *a, **k: pytest.fail("a cell ran"))

    with refusal() as out:
        _run(monkeypatch, "subjects", "run", str(subject), "--out-dir", "out")

    assert out.code == 2 and "a name the run directory keeps for itself: " + product in out.err
    assert not (tmp_path / "out").exists()


def test_a_plugin_cell_lists_its_plugin_delta(subject, tmp_path, monkeypatch):
    """docs/run-directories.md: a cell's own artifact in a subdirectory is listed (RunDir.add_artifact)."""
    subject.write_text(subject.read_text(encoding="utf-8") + """
[[matrix.cells]]
id = "cell-p"
model = "m"
provider = "openai"
harness = "arms-runner"
plugins = ["plugin:truncate:800"]
""", encoding="utf-8")

    _run(monkeypatch, "subjects", "run", str(subject), "--out-dir", "out")

    listed = [a["path"] for a in load_artifact("run", tmp_path / "out" / "run.json")["artifacts"]
              if a["kind"] == "plugin_delta"]
    assert [path.rsplit("/", 1)[0] for path in listed] == list(PRODUCTS)
    assert all(path.split("/")[-1].startswith("plugin-delta-cell-a-to-cell-p-") for path in listed)
    assert all((tmp_path / "out" / path).is_file() for path in listed)


def _with_a_passing_task(subject, tmp_path, monkeypatch) -> None:
    """Give the subject one Harbor task, run by a fake harness whose verifier passes."""
    import dokimi.harnesses.runner
    from dokimi.harnesses.models import HarnessResult

    task = tmp_path / "task-one"
    (task / "environment").mkdir(parents=True)
    (task / "tests").mkdir()
    (task / "tests" / "test.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    (task / "instruction.md").write_text("Edit the code.", encoding="utf-8")
    (task / "task.toml").write_text('[metadata]\ndifficulty = "smoke"\n', encoding="utf-8")
    subject.write_text(subject.read_text(encoding="utf-8").replace(
        'questions = ["q.json"]', 'questions = ["q.json"]\ntasks = ["task-one"]'), encoding="utf-8")

    class Passing:
        def run(self, task, *, model, output_dir, dry_run):
            return HarnessResult(harness="codex", task=task.name, command=[], returncode=0, elapsed_sec=0.0,
                                 reward=1.0, passed=True)

    monkeypatch.setattr(dokimi.harnesses.runner, "create_harness", lambda harness_id, **kw: Passing())


@pytest.mark.parametrize("work_dir, listed", [
    (None, "work/task-runs.json"),
    ("out/../out/w", "w/task-runs.json"),  # a '..' that lands inside the run directory
    ("out", "task-runs.json"),  # the run directory itself
    ("elsewhere", None),  # outside it: run.json cannot list it
])
def test_the_work_cells_take_their_verdicts_and_the_task_runs_are_listed(subject, tmp_path, monkeypatch,
                                                                         work_dir, listed):
    """docs/run-directories.md: "A work cell is pass or fail by its verifier"; run.json lists the
    work's task_runs when it is in the run directory."""
    _with_a_passing_task(subject, tmp_path, monkeypatch)
    extra = ("--work-output-dir", work_dir) if work_dir else ()
    _run(monkeypatch, "subjects", "run", str(subject), "--out-dir", "out", "--work-harnesses", "codex", *extra)

    plan, result = _result(tmp_path / "out")
    work = [r["status"] for c, r in zip(plan["cells"], result["cells"], strict=True) if c["arm"] == "work/codex"]
    assert work == ["pass"]
    record = load_artifact("run", tmp_path / "out" / "run.json")
    assert record["status"] == "complete"
    task_runs = [a["path"] for a in record["artifacts"] if a["kind"] == "task_runs"]
    assert task_runs == ([listed] if listed else [])
    assert (tmp_path / "out" / "subject_scorecard.v2.json").is_file()

def test_a_skip_work_run_of_a_subject_with_tasks_is_complete_without_work(subject, tmp_path, monkeypatch):
    """--skip-work runs no work cell and lists no task_runs, and the run still ends complete."""
    _with_a_passing_task(subject, tmp_path, monkeypatch)
    _run(monkeypatch, "subjects", "run", str(subject), "--out-dir", "out", "--skip-work")

    record = load_artifact("run", tmp_path / "out" / "run.json")
    assert (record["status"], record["stop"]) == ("complete", None)
    assert [a for a in record["artifacts"] if a["kind"] == "task_runs"] == []
    plan, _ = _result(tmp_path / "out")
    assert [c["arm"] for c in plan["cells"] if c["arm"].startswith("work/")] == []


@pytest.mark.parametrize("work_dir", ["results/run-a/work", "results/run-a", "x/../results/run-a/work"])
def test_a_work_output_dir_in_an_earlier_run_is_refused_before_any_cell_runs(subject, tmp_path, monkeypatch,
                                                                            work_dir):
    """docs/run-directories.md: "A run never writes into another run's directory"; its listed task_runs stay."""
    _with_a_passing_task(subject, tmp_path, monkeypatch)
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-a")
    _run(monkeypatch, "subjects", "run", str(subject), "--work-harnesses", "codex")
    earlier = sorted((p.as_posix(), p.read_bytes()) for p in (tmp_path / "results").rglob("*") if p.is_file())
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-new")
    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", lambda *a, **k: pytest.fail("a cell ran"))

    with refusal() as out:
        _run(monkeypatch, "subjects", "run", str(subject), "--work-harnesses", "codex", "--work-output-dir", work_dir)

    assert out.code == 2 and f"--work-output-dir {work_dir} is in another run's directory" in out.err
    assert not (tmp_path / "results" / "run-new").exists()
    assert sorted((p.as_posix(), p.read_bytes()) for p in (tmp_path / "results").rglob("*") if p.is_file()) == earlier


@pytest.mark.parametrize("work_dir", ["out/result.v1.json", "out/run.json/x", "out/../out/plan.v1.json",
                                      "out/Result.V1.json"])  # one file on a case-insensitive filesystem
def test_a_work_output_dir_at_this_runs_own_file_is_refused_before_the_run(subject, tmp_path, monkeypatch, work_dir):
    """A work directory at the run's result.v1.json (or under its run.json) would leave the run without its result."""
    _with_a_passing_task(subject, tmp_path, monkeypatch)
    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", lambda *a, **k: pytest.fail("a cell ran"))

    with refusal() as out:
        _run(monkeypatch, "subjects", "run", str(subject), "--out-dir", "out", "--work-harnesses", "codex",
             "--work-output-dir", work_dir)

    assert out.code == 2 and f"--work-output-dir {work_dir} would write over this run's" in out.err
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(("name", "target"), [("task-runs.json", "run.json"), ("task-runs.md", "result.v1.json"),
                                              ("task-one", "."), ("task-one", "work/task-one"),
                                              ("task-one/codex", "work/task-one/codex"),
                                              ("task-one/codex/run1/run.log", "run.json"),
                                              ("task-one/codex/run1/jobs/out.json", "plan.v1.json"),
                                              ("task-one/codex/run1/jobs/work/run.log", "run.json")])
def test_a_work_path_symlinked_into_an_earlier_run_is_refused_before_any_cell_runs(subject, tmp_path, monkeypatch,
                                                                                  name, target):
    """The writes follow a symlinked task-runs file, cell directory or file a harness writes in a cell, so one that
    points into an earlier run is refused too."""
    _with_a_passing_task(subject, tmp_path, monkeypatch)
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-a")
    _run(monkeypatch, "subjects", "run", str(subject), "--work-harnesses", "codex")
    earlier = sorted((p.as_posix(), p.read_bytes()) for p in (tmp_path / "results").rglob("*") if p.is_file())
    (tmp_path / "scratch" / name).parent.mkdir(parents=True)
    (tmp_path / "scratch" / name).symlink_to(tmp_path / "results" / "run-a" / target)
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-new")
    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", lambda *a, **k: pytest.fail("a cell ran"))

    with refusal() as out:
        _run(monkeypatch, "subjects", "run", str(subject), "--work-harnesses", "codex", "--work-output-dir", "scratch")

    assert out.code == 2 and "--work-output-dir scratch is in another run's directory" in out.err
    assert not (tmp_path / "results" / "run-new").exists()
    assert sorted((p.as_posix(), p.read_bytes()) for p in (tmp_path / "results").rglob("*") if p.is_file()) == earlier


def test_a_harness_file_linked_into_an_earlier_run_from_a_symlinked_cell_is_refused(subject, tmp_path, monkeypatch):
    """A harness writes its files in the cell directory a symlink leads to, so the links there are checked too."""
    _with_a_passing_task(subject, tmp_path, monkeypatch)
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-a")
    _run(monkeypatch, "subjects", "run", str(subject), "--work-harnesses", "codex")
    earlier = sorted((p.as_posix(), p.read_bytes()) for p in (tmp_path / "results").rglob("*") if p.is_file())
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "run.log").symlink_to(tmp_path / "results" / "run-a" / "run.json")
    (tmp_path / "scratch" / "task-one" / "codex").mkdir(parents=True)
    (tmp_path / "scratch" / "task-one" / "codex" / "run1").symlink_to(tmp_path / "elsewhere")
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-new")

    with refusal() as out:
        _run(monkeypatch, "subjects", "run", str(subject), "--work-harnesses", "codex", "--work-output-dir", "scratch")

    assert out.code == 2 and "--work-output-dir scratch is in another run's directory" in out.err
    assert sorted((p.as_posix(), p.read_bytes()) for p in (tmp_path / "results").rglob("*") if p.is_file()) == earlier


@pytest.mark.parametrize("way", ["unlistable cell", "hard link"])
def test_a_harness_file_an_earlier_runs_file_reaches_unseen_is_refused(subject, tmp_path, monkeypatch, way):
    """A cell the check cannot list, or a hard link a harness would write through, may reach an earlier run."""
    _with_a_passing_task(subject, tmp_path, monkeypatch)
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-a")
    _run(monkeypatch, "subjects", "run", str(subject), "--work-harnesses", "codex")
    earlier = sorted((p.as_posix(), p.read_bytes()) for p in (tmp_path / "results").rglob("*") if p.is_file())
    cell = tmp_path / "scratch" / "task-one" / "codex" / "run1"
    cell.mkdir(parents=True)
    if way == "hard link":
        os.link(tmp_path / "results" / "run-a" / "run.json", cell / "prompt.txt")
    else:
        (cell / "run.log").symlink_to(tmp_path / "results" / "run-a" / "run.json")
        cell.chmod(0o300)
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-new")
    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", lambda *a, **k: pytest.fail("a cell ran"))
    try:
        with refusal() as out:
            _run(monkeypatch, "subjects", "run", str(subject), "--work-harnesses", "codex",
                 "--work-output-dir", "scratch")
    finally:
        cell.chmod(0o700)

    assert out.code == 2
    assert not (tmp_path / "results" / "run-new").exists()
    assert sorted((p.as_posix(), p.read_bytes()) for p in (tmp_path / "results").rglob("*") if p.is_file()) == earlier


def test_a_symlink_inside_an_earlier_cells_workspace_is_no_refusal(subject, tmp_path, monkeypatch):
    """Only the paths the work writes are checked: a reused --work-output-dir whose old cell workspace links out
    into a run, or has an unreadable directory, still runs."""
    _with_a_passing_task(subject, tmp_path, monkeypatch)
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-a")
    _run(monkeypatch, "subjects", "run", str(subject), "--work-harnesses", "codex")
    workspace = tmp_path / "scratch" / "task-one" / "codex" / "run1" / "work"
    (workspace / "locked").mkdir(parents=True)
    (workspace / "ref").symlink_to(tmp_path / "results" / "run-a")
    (workspace / "locked").chmod(0)
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-new")
    try:
        _run(monkeypatch, "subjects", "run", str(subject), "--work-harnesses", "codex", "--work-output-dir", "scratch")
    finally:
        (workspace / "locked").chmod(0o700)

    assert load_artifact("run", tmp_path / "results" / "run-new" / "run.json")["status"] == "complete"
    assert (tmp_path / "scratch" / "task-runs.json").is_file()


def test_a_stop_during_the_work_keeps_the_verdicts_of_the_cells_before_it(subject, tmp_path, monkeypatch):
    """docs/run-directories.md: a stop leaves "the cells left" not_run, so a work cell that finished before it
    keeps its verdict."""
    import dokimi.harnesses.runner
    from dokimi.harnesses.models import HarnessResult

    _with_a_passing_task(subject, tmp_path, monkeypatch)

    class StopOnTheSecondRep:
        def run(self, task, *, model, output_dir, dry_run):
            if output_dir.name == "run2":
                raise KeyboardInterrupt
            return HarnessResult(harness="codex", task=task.name, command=[], returncode=0, elapsed_sec=0.0,
                                 reward=0.0, passed=False)

    monkeypatch.setattr(dokimi.harnesses.runner, "create_harness", lambda harness_id, **kw: StopOnTheSecondRep())
    with pytest.raises(KeyboardInterrupt):
        _run(monkeypatch, "subjects", "run", str(subject), "--out-dir", "out", "--work-harnesses", "codex",
             "--reps", "2")

    plan, result = _result(tmp_path / "out")
    work = [(c["rep"], r["status"]) for c, r in zip(plan["cells"], result["cells"], strict=True)
            if c["arm"] == "work/codex"]
    assert work == [(1, "fail"), (2, "not_run")]
    assert load_artifact("run", tmp_path / "out" / "run.json")["status"] == "incomplete"


def test_a_harness_named_twice_runs_its_cells_once(subject, tmp_path, monkeypatch):
    """docs/run-directories.md: "A harness named twice in --work-harnesses runs once" (plan.v1 cell ids are unique)."""
    _with_a_passing_task(subject, tmp_path, monkeypatch)
    _run(monkeypatch, "subjects", "run", str(subject), "--out-dir", "out", "--work-harnesses", "codex,codex")

    plan, result = _result(tmp_path / "out")
    assert [c["arm"] for c in plan["cells"]].count("work/codex") == 1
    assert completeness(plan, result).complete


def test_two_tasks_with_one_name_are_refused_before_the_run(subject, tmp_path, monkeypatch):
    """docs/run-directories.md: "two suite.tasks with one name are refused" (their cell ids would repeat)."""
    _with_a_passing_task(subject, tmp_path, monkeypatch)
    (tmp_path / "other").mkdir()
    shutil.copytree(tmp_path / "task-one", tmp_path / "other" / "task-one")
    subject.write_text(subject.read_text(encoding="utf-8").replace(
        'tasks = ["task-one"]', 'tasks = ["task-one", "other/task-one"]'), encoding="utf-8")

    with refusal() as out:
        _run(monkeypatch, "subjects", "run", str(subject), "--out-dir", "out", "--work-harnesses", "codex")

    assert out.code == 2 and "names more than one task task-one" in out.err
    assert not (tmp_path / "out").exists()


def _work_run(tmp_path, subject, rows: list[dict], *, dry_run: bool = False) -> list[tuple[str, str]]:
    """The (task, status) of each work cell after ``record_work`` reads ``rows``."""
    descriptor = load_subject(subject)
    work = Work(harnesses=["codex"], model="m", tasks={t: tmp_path / t for t in ("t1", "t2", "t3")}, repeats=1)
    with open_run(tmp_path, out_dir=tmp_path / "w") as run:
        plan = run.write_plan(subject_plan(descriptor, questions=["q.json"] * 2, cells=[], arms=[], judge=None,
                                           work=work))
        for row in rows:
            record_work(run, row, "m", dry_run=dry_run)
    result = load_artifact("result", tmp_path / "w" / "result.v1.json")
    return [(c["task"], r["status"]) for c, r in zip(plan["cells"], result["cells"], strict=True)]


def test_a_work_cell_takes_its_rows_verdict(subject, tmp_path):
    """docs/run-directories.md: "A work cell is pass or fail by its verifier, infra_error when the row has
    no verdict" (harnesses/runner.py is_errored)."""
    rows = [{"task": "t1", "harness": "codex", "passed": True, "metrics": {}},
            {"task": "t2", "harness": "codex", "passed": False, "metrics": {}},
            {"task": "t3", "harness": "codex", "passed": False, "metrics": {"error": "docker build failed"}}]

    assert _work_run(tmp_path, subject, rows) == [("t1", "pass"), ("t2", "fail"), ("t3", "infra_error")]


def test_a_dry_run_measures_no_work_cell(subject, tmp_path):
    """docs/run-directories.md: a work cell is "not_run under --work-dry-run"."""
    rows = [{"task": t, "harness": "codex", "passed": False, "metrics": {"dry_run": True}} for t in ("t1", "t2")]

    assert _work_run(tmp_path, subject, rows, dry_run=True) == [("t1", "not_run"), ("t2", "not_run"),
                                                                 ("t3", "not_run")]


def test_the_tasks_suite_hash_follows_the_tasks_content(subject, tmp_path):
    """plan.v1 suites[].hash: "digest of the suite's task/question content"."""
    task = tmp_path / "t1"
    task.mkdir()
    (task / "instruction.md").write_text("Edit the code.", encoding="utf-8")

    def tasks_hash() -> str:
        work = Work(harnesses=["codex"], model="m", tasks={"t1": task}, repeats=1)
        plan = subject_plan(load_subject(subject), questions=["q.json"] * 2, cells=[], arms=[], judge=None,
                            work=work)
        return next(suite["hash"] for suite in plan["suites"] if suite["id"] == "suite.tasks")

    before = tasks_hash()
    (task / "instruction.md").write_text("Edit the other code.", encoding="utf-8")
    assert tasks_hash() != before


def test_a_bundles_fingerprint_follows_its_members_content(subject, tmp_path):
    """plan.v1 subjects[].fingerprint: the subject's content digest; a bundle may have no ref, so its members'
    kinds, refs and content make it."""
    from dokimi.subjects.scorecard import _digest_ref

    def fingerprint() -> str:
        plan = subject_plan(load_subject(subject), questions=["q.json"] * 2, cells=[], arms=[], judge=None,
                            work=None)
        return plan["subjects"][0]["fingerprint"]

    def edit(old: str, new: str) -> None:
        subject.write_text(subject.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")

    assert fingerprint() == _digest_ref("local:docs.md", base=tmp_path)
    for name in ("skill", "renamed"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "SKILL.md").write_text("Use the first API.", encoding="utf-8")
    edit('kind = "doc-source"\nref = "local:docs.md"', """\
kind = "bundle"
members = [{kind = "skill", ref = "skill"}, {kind = "mcp", ref = "mcp:http=https://mcp.example/mcp"}]""")
    seen = [fingerprint()]
    (tmp_path / "skill" / "SKILL.md").write_text("Use the second API.", encoding="utf-8")
    seen.append(fingerprint())
    edit('ref = "skill"', 'ref = "renamed"')  # the same content under another path
    (tmp_path / "renamed" / "SKILL.md").write_text("Use the second API.", encoding="utf-8")
    seen.append(fingerprint())
    edit('kind = "skill"', 'kind = "doc-source"')
    seen.append(fingerprint())
    edit("mcp.example", "mcp.example.org")
    seen.append(fingerprint())
    assert len(set(seen)) == len(seen)


def test_an_arm_that_answered_nothing_is_an_infra_error(subject, tmp_path):
    """result.v1: infra_error is recorded but not a measurement; an arm with no answer measured nothing."""
    from dokimi.eval.cells import MatrixCellDescriptor

    cell = MatrixCellDescriptor(name="cell-a", model="m", provider="openai", harness="arms-runner")
    arms = tmp_path / "arms.json"
    arms.write_text(json.dumps({"model": "m-resolved", "answers": [
        {"question_id": "q1", "arms": {"baseline": {"answer": "x"}, "docs": {"answer": "partial", "error": "429"}}},
        {"question_id": "q2", "arms": {"baseline": {"answer": "y"}, "docs": {"answer": "", "error": None}}},
    ]}), encoding="utf-8")
    with open_run(tmp_path, out_dir=tmp_path / "r") as run:
        plan = run.write_plan(subject_plan(load_subject(subject), questions=["q.json"] * 2, cells=[cell],
                                           arms=["baseline", "docs"], judge=None, work=None))
        record_matrix(run, PRODUCTS[0], [cell], ["baseline", "docs"], {"cell-a": arms})
    result = load_artifact("result", tmp_path / "r" / "result.v1.json")

    statuses = [(c["arm"], c["task"], r["status"], r["model"])
                for c, r in zip(plan["cells"], result["cells"], strict=True)][:2]
    assert statuses == [("cell-a/baseline", PRODUCTS[0], "inconclusive", "m-resolved"),
                        ("cell-a/docs", PRODUCTS[0], "infra_error", "m-resolved")]


def test_a_cell_stopped_by_a_run_wide_failure_is_an_infra_error(subject, tmp_path):
    """docs/run-directories.md: a cell that "stopped on a run-wide failure" (arms.v1 terminated) is infra_error."""
    from dokimi.eval.cells import MatrixCellDescriptor

    cell = MatrixCellDescriptor(name="cell-a", model="m", provider="openai", harness="arms-runner")
    arms = tmp_path / "arms.json"
    arms.write_text(json.dumps({"model": "m", "terminated": {"reason": "usage limit"}, "answers": [
        {"question_id": "q1", "arms": {"baseline": {"answer": "x"}, "docs": {"answer": "y"}}}]}), encoding="utf-8")
    with open_run(tmp_path, out_dir=tmp_path / "r") as run:
        run.write_plan(subject_plan(load_subject(subject), questions=["q.json"] * 2, cells=[cell],
                                    arms=["baseline", "docs"], judge=None, work=None))
        record_matrix(run, PRODUCTS[0], [cell], ["baseline", "docs"], {"cell-a": arms})
    cells = load_artifact("result", tmp_path / "r" / "result.v1.json")["cells"][:2]

    assert [(c["status"], c["detail"]) for c in cells] == [
        ("infra_error", "1 of 1 questions answered; the cell stopped: usage limit")] * 2


@pytest.mark.parametrize("path", ["../elsewhere.json", "/abs/elsewhere.json", "."])
def test_an_artifact_outside_the_run_directory_is_not_listed(tmp_path, path):
    """run.v1: artifact paths are relative to the run directory, with no '..'."""
    with open_run(tmp_path, out_dir=tmp_path / "r") as run:
        with pytest.raises(ValueError):
            run.add_artifact("arms", run.path / path if not path.startswith("/") else path)
        with pytest.raises(ValueError, match="writes its result itself"):
            run.add_artifact("result", run.path / "x.json")
