# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`arms run` and `arms matrix-run` write a run directory (#94 R2, R-3; docs/run-directories.md)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import dokimi.eval.arm_runner as arm_runner_mod
import dokimi.eval.arms_run as arms_run
from dokimi import cli, llm_cli
from dokimi.artifacts import load_artifact
from dokimi.runner.plan import completeness
from tests.cli_refusal import refusal

PROJECT = Path(__file__).resolve().parents[1]
PROFILE = PROJECT / "data" / "agent_profiles" / "concise_expert.md"
ARMS = f"baseline,profile:{PROFILE}"
ARM_NAMES = ["baseline", "profile:concise_expert"]


@pytest.fixture
def calls(tmp_path, monkeypatch) -> list:
    """A fake model that answers every call; cwd is ``tmp_path``, the runs root its ``results/``."""
    made: list = []

    def fake(prompt, model, provider="openai", **kw):
        made.append(prompt)
        return f"answer {len(made)}", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", fake)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    monkeypatch.delenv("DOKIMI_RESPONSE_CACHE", raising=False)
    (tmp_path / "q.json").write_text(json.dumps([{"id": f"q{i}", "question": f"How do I do {i}?"} for i in range(2)]),
                                     encoding="utf-8")
    (tmp_path / "cells.json").write_text(json.dumps({"cells": [
        {"name": name, "model": "m", "provider": "openai", "harness": "arms-runner"} for name in ("c1", "c2")]}),
        encoding="utf-8")
    return made


def _run(monkeypatch, *argv: str) -> None:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    cli.main()


def _arms(*extra: str, arms: str = ARMS) -> list[str]:
    return ["arms", "run", "--product", "onedal", "--questions", "q.json", "--arm", arms, "--concurrency", "1",
            *extra]


def _matrix(*extra: str) -> list[str]:
    return ["arms", "matrix-run", "--product", "onedal", "--questions", "q.json", "--arm", ARMS,
            "--matrix-cells", "cells.json", "--concurrency", "1", *extra]


def _listed(run_dir: Path) -> set[tuple[str, str]]:
    return {(a["kind"], a["path"]) for a in load_artifact("run", run_dir / "run.json")["artifacts"]}


def _cells(run_dir: Path) -> list[tuple[str, int, str]]:
    """Each planned cell's arm, rep and result status."""
    plan = load_artifact("plan", run_dir / "plan.v1.json")
    result = load_artifact("result", run_dir / "result.v1.json")
    return [(c["arm"], c["rep"], r["status"]) for c, r in zip(plan["cells"], result["cells"], strict=True)]


def _fake_judge(monkeypatch) -> list[str]:
    class Judge:
        model, provider, temperature, prompt_sha256 = "fake-judge", "fake-provider", None, "sha256:fake"

        def score_answer(self, library_name, question, answer, context="", ground_truth=None):
            return {"aggregate": 50 + len(answer) % 7, "correctness": 3}

    monkeypatch.setattr(arms_run, "_build_judge", lambda config: Judge())
    return ["--judge", "--judge-provider", "openai", "--judge-model", "gpt-4o"]


def test_an_arms_run_lands_in_one_directory_under_the_runs_root(calls, tmp_path, monkeypatch):
    """docs/run-directories.md: "arms run and arms matrix-run run in a run directory: ... else
    <runs root>/<run_id>"; "A run never writes into another run's directory"."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-a")
    _run(monkeypatch, *_arms())

    run_dir = tmp_path / "results" / "run-a"
    assert [p.name for p in (tmp_path / "results").iterdir()] == ["run-a"]
    record = load_artifact("run", run_dir / "run.json")
    assert (record["status"], record["stop"], record["name"]) == ("complete", None, None)
    assert _listed(run_dir) == {("plan", "plan.v1.json"), ("result", "result.v1.json"), ("arms", "arms.v1.json")}
    assert sorted(p.name for p in run_dir.iterdir()) == [
        "arms.v1.json", "arms.v1.md", "plan.v1.json", "result.v1.json", "run.json"]
    assert _cells(run_dir) == [(arm, 1, "inconclusive") for arm in ARM_NAMES]
    result = load_artifact("result", run_dir / "result.v1.json")
    assert result["cells"][0]["detail"].startswith("2 of 2 questions answered")
    assert load_artifact("arms", run_dir / "arms.v1.json")["run_id"] == "run-a"

    paid = len(calls)
    with refusal() as out:  # a second command with the same id
        _run(monkeypatch, *_arms())
    assert out.code == 2 and "already exists" in out.err
    assert len(calls) == paid  # refused before any call


def test_the_plan_pins_the_arms_content_and_the_questions(calls, tmp_path, monkeypatch):
    """docs/run-directories.md: "The plan's subjects are the arm specs, each pinned by the digest of the
    content it reads, and its suite is the question file"."""
    profile = tmp_path / "p.md"
    profile.write_text("Be brief.", encoding="utf-8")
    arms = f"baseline,profile:{profile}"
    _run(monkeypatch, *_arms("--out-dir", "a", arms=arms))
    profile.write_text("Be thorough.", encoding="utf-8")
    _run(monkeypatch, *_arms("--out-dir", "b", arms=arms))

    first, second = (load_artifact("plan", tmp_path / d / "plan.v1.json") for d in ("a", "b"))
    assert [s["id"] for s in first["subjects"]] == ["baseline", f"profile:{profile}", "answerer"]
    assert first["subjects"][0] == second["subjects"][0] and first["subjects"][2] == second["subjects"][2]
    assert first["subjects"][1]["fingerprint"] != second["subjects"][1]["fingerprint"]
    assert first["suites"] == second["suites"] and first["suites"][0]["id"] == "onedal"
    assert (first["grader"]["id"], first["harnesses"], first["varied_variable"]) == ("unjudged", ["arms-runner"], "context")


@pytest.mark.parametrize("source", ["local", "okf"])
def test_the_plan_pins_a_doc_source_by_its_files(source, tmp_path, monkeypatch):
    """docs/run-directories.md: each arm spec is "pinned by the digest of the content it reads": the
    files of an okf: bundle as those of a local: directory."""
    from dokimi.runs.arms_plan import arms_plan

    monkeypatch.chdir(tmp_path)
    (tmp_path / "d").mkdir()
    spec = f"docs:{source}:./d"

    def fingerprint(text: str) -> str:
        (tmp_path / "d" / "a.md").write_text(text, encoding="utf-8")
        plan = arms_plan(specs=[spec], questions="q.json", product="p", cells=[], harnesses=[], judge=None)
        return plan["subjects"][0]["fingerprint"]

    assert fingerprint("old") != fingerprint("new")


def test_name_names_the_directory_and_out_gets_copies(calls, tmp_path, monkeypatch):
    """docs/run-directories.md: "<runs root>/NAME with --name NAME"; "--out FILE and --out-md FILE also get
    copies ... --out alone puts the report's copy beside it, as .md"."""
    _run(monkeypatch, *_arms("--name", "nightly-7", "--out", "copies/arms.json"))

    run_dir = tmp_path / "results" / "nightly-7"
    assert load_artifact("run", run_dir / "run.json")["name"] == "nightly-7"
    assert (tmp_path / "copies" / "arms.json").read_bytes() == (run_dir / "arms.v1.json").read_bytes()
    assert (tmp_path / "copies" / "arms.md").read_bytes() == (run_dir / "arms.v1.md").read_bytes()


def test_runs_rm_frees_a_matrix_run_stopped_before_its_first_answer(calls, tmp_path, monkeypatch):
    """docs/run-directories.md: a directory "runs rm or runs gc emptied, so its name can be used again", also
    one whose matrix run was stopped before any cell saved a file, which leaves cells/ empty."""
    def stop(prompt, model, provider="openai", **kw):
        raise KeyboardInterrupt

    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", stop)
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-a")
    with pytest.raises(KeyboardInterrupt):
        _run(monkeypatch, *_matrix("--name", "nightly"))
    nightly = tmp_path / "results" / "nightly"
    assert (nightly / "cells").is_dir() and not any((nightly / "cells").iterdir())

    _run(monkeypatch, "runs", "rm", "run-a")
    assert list(nightly.iterdir()) == []


def test_a_stopped_run_leaves_run_json_incomplete_the_answers_and_a_result(tmp_path, monkeypatch, calls):
    """docs/run-directories.md: "gets Ctrl-C (KeyboardInterrupt) | incomplete | interrupted | the cells left are
    not_run"; arms.v1.partial.json holds "the answers so far, left by a stop or a crash"."""
    def stop_at_the_second_question(prompt, model, provider="openai", **kw):
        calls.append(prompt)
        if len(calls) == 3:
            raise KeyboardInterrupt
        return "answer", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", stop_at_the_second_question)
    with pytest.raises(KeyboardInterrupt):
        _run(monkeypatch, *_arms("--out-dir", "out", "--out", "copy.json"))

    run_dir = tmp_path / "out"
    record = load_artifact("run", run_dir / "run.json")
    assert (record["status"], record["stop"]["reason"]) == ("incomplete", "interrupted")
    assert _cells(run_dir) == [(arm, 1, "not_run") for arm in ARM_NAMES]
    assert load_artifact("result", run_dir / "result.v1.json")["cells"][0]["detail"] == (
        "the run stopped before this cell (interrupted)")
    assert ("arms", "arms.v1.partial.json") in _listed(run_dir)
    partial = json.loads((run_dir / "arms.v1.partial.json").read_text(encoding="utf-8"))
    assert partial["partial"].pop("resume_fingerprint").startswith("sha256:")
    assert partial["partial"] == {"questions_requested": 2, "questions_recorded": 1}
    assert not (run_dir / "arms.v1.json").exists() and not (tmp_path / "copy.json").exists()


def test_a_failure_while_answering_ends_the_run_failed_and_exits_1(calls, tmp_path, monkeypatch):
    """docs/run-directories.md: "Another failure of arms run while it answers (a judge error, say) exits 1 and
    ends the run failed, with arms.v1.partial.json listed when it kept answers"."""
    judged = _fake_judge(monkeypatch)

    def judge(*a, **k):
        raise ValueError("judge broke")

    monkeypatch.setattr(arms_run, "_judge_records", judge)
    with refusal() as out:
        _run(monkeypatch, *_arms("--out-dir", "out", *judged))

    assert out.code == 1
    assert f"judge broke (2 answered questions are kept in {Path('out') / 'arms.v1.partial.json'})" in out.err
    record = load_artifact("run", tmp_path / "out" / "run.json")
    assert (record["status"], record["stop"]["reason"]) == ("failed", "error")
    assert "judge broke" in record["stop"]["detail"]
    assert ("arms", "arms.v1.partial.json") in _listed(tmp_path / "out")


@pytest.mark.parametrize("reps", [[], ["--reps", "2"]])
def test_a_cell_whose_arms_file_cannot_be_saved_is_not_measured(calls, tmp_path, monkeypatch, reps):
    """docs/run-directories.md: "A cell is recorded once its arms.v1 file is saved (the run, a repetition, a
    matrix cell)"."""
    def refuse(output, path):
        raise PermissionError(13, "denied", str(path))

    monkeypatch.setattr(arm_runner_mod.ArmRunner, "save", staticmethod(refuse))
    with refusal() as out:
        _run(monkeypatch, *_arms("--out-dir", "out", *reps, *(_fake_judge(monkeypatch) if reps else [])))

    assert out.code == 2
    assert load_artifact("run", tmp_path / "out" / "run.json")["status"] == "failed"
    assert {status for _, _, status in _cells(tmp_path / "out")} == {"not_run"}


@pytest.mark.parametrize("reps", [[], ["--reps", "2"]])
def test_a_cell_whose_report_cannot_be_written_is_still_measured(calls, tmp_path, monkeypatch, reps):
    """A cell is recorded once its arms.v1 file is saved: a report that then fails to write (exit 2) leaves
    the saved answers measured, and the cells not reached not_run."""
    import dokimi.commands._output as output_mod

    def refuse(path, text):
        raise PermissionError(13, "denied", str(path))

    monkeypatch.setattr(output_mod, "write_report_text", refuse)
    with refusal() as out:
        _run(monkeypatch, *_arms("--out-dir", "out", *reps, *(_fake_judge(monkeypatch) if reps else [])))

    assert out.code == 2 and "arms.v1" in out.err
    assert (tmp_path / "out" / ("arms.v1.rep1.json" if reps else "arms.v1.json")).is_file()
    expected = [(arm, 1, "inconclusive") for arm in ARM_NAMES] + [(arm, 2, "not_run") for arm in ARM_NAMES if reps]
    assert _cells(tmp_path / "out") == expected


def test_a_run_wide_failure_is_an_infra_error_and_the_run_ends_incomplete(calls, tmp_path, monkeypatch):
    """docs/run-directories.md: a cell "whose run stopped on a run-wide failure (a usage limit, no login), is
    infra_error"; "A run-wide failure exits 1 and the run ends incomplete by its cells, with no stop"."""
    def limit(prompt, model, provider="openai", **kw):
        calls.append(prompt)
        if len(calls) == 3:
            raise llm_cli.CliCallError("usage limit exceeded", retryable=False, run_wide=True)
        return "answer", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", limit)
    (tmp_path / "q.json").write_text(json.dumps([{"id": f"q{i}", "question": f"How do I do {i}?"} for i in range(5)]),
                                     encoding="utf-8")
    with refusal() as out:
        _run(monkeypatch, *_arms("--out-dir", "out"))

    assert out.code == 1 and "usage limit exceeded" in out.err
    record = load_artifact("run", tmp_path / "out" / "run.json")
    assert (record["status"], record["stop"]) == ("incomplete", None)
    assert _cells(tmp_path / "out") == [(arm, 1, "infra_error") for arm in ARM_NAMES]
    assert load_artifact("result", tmp_path / "out" / "result.v1.json")["cells"][0]["detail"] == (
        "1 of 5 questions answered; the cell stopped: usage limit exceeded")  # of the questions asked, not recorded
    assert ("arms", "arms.v1.json") in _listed(tmp_path / "out")


def test_reps_plan_a_cell_per_arm_and_rep_and_pool_in_the_directory(calls, tmp_path, monkeypatch):
    """docs/run-directories.md: "one cell per rep with --reps N"; arms.v1.rep<k>.json "with --reps N, each
    repetition", arms_reps.v1.json "the pooled comparison"."""
    _run(monkeypatch, *_arms("--out-dir", "out", "--reps", "2", "--out", "pool.json", *_fake_judge(monkeypatch)))

    run_dir = tmp_path / "out"
    assert load_artifact("run", run_dir / "run.json")["status"] == "complete"
    assert _cells(run_dir) == [(arm, rep, "inconclusive") for rep in (1, 2) for arm in ARM_NAMES]
    assert _listed(run_dir) == {("plan", "plan.v1.json"), ("result", "result.v1.json"),
                                ("arms_reps", "arms_reps.v1.json"),
                                ("arms", "arms.v1.rep1.json"), ("arms", "arms.v1.rep2.json")}
    pooled = load_artifact("arms_reps", run_dir / "arms_reps.v1.json")
    assert pooled["inputs"] == [str(Path("out") / f"arms.v1.rep{k}.json") for k in (1, 2)]
    assert (tmp_path / "pool.json").read_bytes() == (run_dir / "arms_reps.v1.json").read_bytes()
    grader = load_artifact("plan", run_dir / "plan.v1.json")["grader"]["id"]
    assert grader == "judge:openai/gpt-4o"


def test_a_matrix_run_lands_in_one_directory(calls, tmp_path, monkeypatch):
    """docs/run-directories.md: "<matrix cell>/<arm> for arms matrix-run"; cells/<cell>.json "one arms.v1 per
    matrix cell", matrix-rollup.json "the rollup"."""
    _run(monkeypatch, *_matrix("--name", "m", "--out", "rollup.json"))

    run_dir = tmp_path / "results" / "m"
    assert load_artifact("run", run_dir / "run.json")["status"] == "complete"
    assert _cells(run_dir) == [(f"{c}/{arm}", 1, "inconclusive") for c in ("c1", "c2") for arm in ARM_NAMES]
    assert _listed(run_dir) == {("plan", "plan.v1.json"), ("result", "result.v1.json"),
                                ("matrix_rollup", "matrix-rollup.json"),
                                ("arms", "cells/c1.json"), ("arms", "cells/c2.json")}
    assert (tmp_path / "rollup.json").read_bytes() == (run_dir / "matrix-rollup.json").read_bytes()
    assert (tmp_path / "rollup.md").is_file()


def test_a_judged_matrix_runs_plan_names_its_grader(calls, tmp_path, monkeypatch):
    """A judged matrix-run's plan names its judge as the grader, as an arms run's does, so an unjudged
    matrix result does not match the plan of a judged one."""
    _run(monkeypatch, *_matrix("--out-dir", "u"))
    _run(monkeypatch, *_matrix("--out-dir", "j", *_fake_judge(monkeypatch)))

    plans = [load_artifact("plan", tmp_path / d / "plan.v1.json") for d in ("u", "j")]
    assert [p["grader"]["id"] for p in plans] == ["unjudged", "judge:openai/gpt-4o"]
    digests = [load_artifact("result", tmp_path / d / "result.v1.json")["plan_digest"] for d in ("u", "j")]
    assert digests[0] != digests[1]


@pytest.mark.parametrize("change", [("--plugins", "plugin:truncate:800"), ("--model", "anthropic/m")],
                         ids=["plugins", "provider"])
def test_an_arms_runs_plugins_and_provider_are_in_the_plan(change, calls, tmp_path, monkeypatch):
    """docs/run-directories.md: the plan of an ``arms run`` pins its provider, model, harness and plugins, so a
    result of a run under other plugins or another provider does not match its plan."""
    _run(monkeypatch, *_arms("--out-dir", "a", "--model", "openai/m"))
    _run(monkeypatch, *_arms("--out-dir", "b", "--model", "openai/m", *change))

    digests = [load_artifact("result", tmp_path / d / "result.v1.json")["plan_digest"] for d in ("a", "b")]
    assert digests[0] != digests[1]


@pytest.mark.parametrize("change", [{"plugins": ["plugin:truncate:800"]}, {"provider": "anthropic"}],
                         ids=["plugins", "provider"])
def test_a_matrix_cells_plugins_and_provider_are_in_the_plan(change, calls, tmp_path, monkeypatch):
    """docs/run-directories.md: the plan pins each matrix cell's provider, model, harness and plugins, so a
    result of the old cell does not match the plan of the changed one."""
    def cells(**extra: object) -> None:
        cell = {"name": "c1", "model": "m", "provider": "openai", "harness": "arms-runner", **extra}
        (tmp_path / "cells.json").write_text(json.dumps({"cells": [cell]}), encoding="utf-8")

    cells()
    _run(monkeypatch, *_matrix("--out-dir", "a"))
    cells(**change)
    _run(monkeypatch, *_matrix("--out-dir", "b"))

    digests = [load_artifact("result", tmp_path / d / "result.v1.json")["plan_digest"] for d in ("a", "b")]
    assert digests[0] != digests[1]


@pytest.mark.parametrize("command", [_arms, _matrix])
def test_a_copy_hard_linked_to_an_earlier_run_leaves_that_run_as_it_was(calls, tmp_path, monkeypatch, command):
    """A --out / --out-md copy that is a hard link to an earlier run's files gets a new file: the earlier run's
    record and report keep what they held (docs/run-directories.md: a copy never replaces a run's own files)."""
    _run(monkeypatch, *_arms("--name", "old"))
    old = tmp_path / "results" / "old"
    before = {name: (old / name).read_bytes() for name in ("run.json", "arms.v1.md")}
    os.link(old / "run.json", tmp_path / "copy.json")
    os.link(old / "arms.v1.md", tmp_path / "copy.md")

    _run(monkeypatch, *command("--name", "new", "--out", "copy.json"))

    assert {name: (old / name).read_bytes() for name in before} == before
    new = tmp_path / "results" / "new"
    primary = new / ("arms.v1.json" if command is _arms else "matrix-rollup.json")
    assert (tmp_path / "copy.json").read_bytes() == primary.read_bytes()
    assert (tmp_path / "copy.md").read_bytes() == primary.with_suffix(".md").read_bytes()


def test_a_copy_at_a_symlink_replaces_the_file_it_points_to(calls, tmp_path, monkeypatch):
    """A --out / --out-md at a symlink keeps the link and writes the file it resolves to, as save_artifact does."""
    for name in ("shared.json", "shared.md"):
        (tmp_path / name).write_text("OLD", encoding="utf-8")
    (tmp_path / "link.json").symlink_to("shared.json")
    (tmp_path / "link.md").symlink_to("shared.md")

    _run(monkeypatch, *_arms("--name", "new", "--out", "link.json"))

    new = tmp_path / "results" / "new"
    assert [(tmp_path / name).is_symlink() for name in ("link.json", "link.md")] == [True, True]
    assert (tmp_path / "shared.json").read_bytes() == (new / "arms.v1.json").read_bytes()
    assert (tmp_path / "shared.md").read_bytes() == (new / "arms.v1.md").read_bytes()


def test_a_stop_in_a_later_matrix_cell_keeps_the_cells_saved_before_it(calls, tmp_path, monkeypatch):
    """docs/run-directories.md: "A cell is recorded once its arms.v1 file is saved (the run, a repetition, a
    matrix cell), so a stop in a later one keeps it"."""
    def stop_in_c2(prompt, model, provider="openai", **kw):
        calls.append(prompt)
        if len(calls) == 5:  # c2's first call: c1 answered both questions with both arms
            raise KeyboardInterrupt
        return "answer", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", stop_in_c2)
    with pytest.raises(KeyboardInterrupt):
        _run(monkeypatch, *_matrix("--out-dir", "out"))

    run_dir = tmp_path / "out"
    record = load_artifact("run", run_dir / "run.json")
    assert (record["status"], record["stop"]["reason"]) == ("incomplete", "interrupted")
    assert [status for _, _, status in _cells(run_dir)] == ["inconclusive"] * 2 + ["not_run"] * 2
    assert ("arms", "cells/c1.json") in _listed(run_dir)
    plan = load_artifact("plan", run_dir / "plan.v1.json")
    assert not completeness(plan, load_artifact("result", run_dir / "result.v1.json")).complete


def test_a_matrix_cell_refused_in_setup_makes_no_directory(calls, tmp_path, monkeypatch):
    """docs/run-directories.md: "arms matrix-run makes the directory only once every cell is set up, so a cell
    refused in setup (exit 2) leaves none"."""
    (tmp_path / "cells.json").write_text(json.dumps({"cells": [
        {"name": "c1", "model": "m", "provider": "openai", "harness": "arms-runner"},
        {"name": "c2", "model": "m", "provider": "openai", "harness": "arms-runner", "plugins": ["plugin:nope"]}]}),
        encoding="utf-8")
    with refusal() as out:
        _run(monkeypatch, *_matrix("--out-dir", "out"))
    assert out.code == 2 and calls == []
    assert not (tmp_path / "out").exists() and not (tmp_path / "results").exists()


@pytest.mark.parametrize(("argv", "message"), [
    (("--out-dir", "taken"), "already exists"),
    (("--out-dir", "out", "--name", "n"), "give one of them"),
    (("--name", "../up"), "run name '../up'"),
    (("--out-dir", "out", "--out", "earlier/arms.json"), "is in a run directory"),
    (("--out-dir", "out/run", "--out", "out"), "holds the run directory"),
    (("--out-dir", "out", "--out", "blocker/arms.json"), "is not a writable directory"),
    (("--out-dir", "out", "--out-md", "adir"), "it is a directory"),
    (("--out-dir", "blocker/out",), "cannot make run directory"),
    (("--out-dir", "out", "--out", "report.md"), "are both report.md"),
    (("--out-dir", "out", "--out", "x.json", "--out-md", "./x.json"), "are both x.json"),
    (("--out-dir", "out", "--out", "pool.json", "--out-md", "linked.md"), "are both pool.json"),
    (("--out-dir", "out", "--out", "copies/report.json", "--out-md", "copies"), "inside each other"),
    (("--out-dir", "out", "--out", "copies", "--out-md", "copies/report.md"), "inside each other"),
    (("--out-dir", "out", "--out", "dangling.json"), "points into a missing directory"),
])
@pytest.mark.parametrize("command", [_arms, _matrix])
def test_a_refused_directory_or_copy_is_refused_before_any_call(calls, tmp_path, monkeypatch, argv, message,
                                                                command):
    """docs/run-directories.md: "Before any paid call, the command refuses (exit 2) a directory that is not new
    or empty, a bad --name, --name with --out-dir, a --out and --out-md that name one file or are inside each
    other, and a copy that is in a run directory, would hold this run's directory, is a directory or has a parent
    it cannot write (at a symlink: the file it points to)"."""
    (tmp_path / "taken").mkdir()
    (tmp_path / "taken" / "f").write_text("x", encoding="utf-8")
    (tmp_path / "earlier").mkdir()
    (tmp_path / "earlier" / "run.json").write_text("{}", encoding="utf-8")
    (tmp_path / "blocker").write_text("x", encoding="utf-8")
    (tmp_path / "adir").mkdir()
    (tmp_path / "pool.json").write_text("", encoding="utf-8")
    os.link(tmp_path / "pool.json", tmp_path / "linked.md")
    (tmp_path / "dangling.json").symlink_to("missing/report.json")
    probed = []
    monkeypatch.setattr(arms_run, "prepare_arms", lambda *a, **k: probed.append(a))
    with refusal() as out:
        _run(monkeypatch, *command(*argv))
    assert out.code == 2 and message in out.err
    assert calls == [] and probed == []
    assert not (tmp_path / "out").exists() and not (tmp_path / "results").exists()


@pytest.mark.parametrize("command", [_arms, _matrix])
def test_a_runs_root_that_is_a_file_is_refused_before_any_call(calls, tmp_path, monkeypatch, command):
    """docs/run-directories.md: "So is a directory that cannot be made: a runs root ... that is a file"; arms run
    and matrix-run refuse it "Before any paid call"."""
    (tmp_path / "rootfile").write_text("x", encoding="utf-8")
    monkeypatch.setenv("DOKIMI_RUNS_DIR", "rootfile")
    probed = []
    monkeypatch.setattr(arms_run, "prepare_arms", lambda *a, **k: probed.append(a))
    with refusal() as out:
        _run(monkeypatch, *command())
    assert out.code == 2 and "cannot make run directory rootfile" in out.err
    assert calls == [] and probed == []


def test_runs_list_show_rm_and_gc_treat_the_directory_as_one_run(calls, tmp_path, monkeypatch, capsys):
    """docs/run-directories.md: artifacts "carry the run's envelope like any artifact, so runs list groups them,
    with run.json, as one run"."""
    for run_id in ("run-a", "run-b"):
        monkeypatch.setenv("DOKIMI_RUN_ID", run_id)
        _run(monkeypatch, *_arms())
    monkeypatch.delenv("DOKIMI_RUN_ID")
    capsys.readouterr()
    run_a = tmp_path / "results" / "run-a"
    written = sorted(p.relative_to(tmp_path / "results").as_posix() for p in run_a.glob("*.json"))

    _run(monkeypatch, "runs", "list", "--json")
    assert sorted(r["run_id"] for r in json.loads(capsys.readouterr().out)["data"]["runs"]) == ["run-a", "run-b"]
    _run(monkeypatch, "runs", "show", "run-a", "--json")
    assert sorted(a["path"] for a in json.loads(capsys.readouterr().out)["data"]["artifacts"]) == written
    _run(monkeypatch, "runs", "rm", "run-a")
    assert list(run_a.iterdir()) == []  # its report too: the directory is free again
    _run(monkeypatch, "runs", "gc", "--older-than", "0d")
    assert list((tmp_path / "results" / "run-b").iterdir()) == []


@pytest.mark.parametrize("command", [_arms, _matrix])
def test_runs_rm_frees_a_named_run_directory_for_the_next_run(command, calls, tmp_path, monkeypatch, capsys):
    """docs/runs.md: a run with a directory of its own also takes "the report beside each of its artifacts
    there" and the subdirectories it leaves empty; docs/run-directories.md: a directory "runs rm or runs gc
    emptied, so its name can be used again". A file of the user's in it stays."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-a")
    _run(monkeypatch, *command("--name", "nightly"))
    nightly = tmp_path / "results" / "nightly"
    mine = ["notes.txt", "plan.v1.md", "result.v1.md", "run.md"]  # no report is written beside the records
    for name in mine:
        (nightly / name).write_text("mine", encoding="utf-8")
    capsys.readouterr()

    _run(monkeypatch, "runs", "rm", "run-a")
    assert sorted(p.name for p in nightly.iterdir()) == mine
    assert " and " + ("3 reports" if command is _matrix else "1 report") + "," in capsys.readouterr().out
    for name in mine:
        (nightly / name).unlink()
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-b")
    _run(monkeypatch, *command("--name", "nightly"))
    assert load_artifact("run", nightly / "run.json")["run_id"] == "run-b"
