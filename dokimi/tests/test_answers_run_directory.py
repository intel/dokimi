# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`answers generate` writes a run directory (#94 R2, R-6; docs/run-directories.md)."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import pytest

import dokimi.eval.arm_runner
import dokimi.mcp.factory
from dokimi import cli
from dokimi.artifacts import load_artifact
from dokimi.commands import answers
from dokimi.defaults import DEFAULT_ANSWER_MODEL, DEFAULT_ANSWER_PROVIDER
from tests.answers_command_helpers import _stub_generate
from tests.cli_refusal import refusal


@pytest.fixture
def calls(tmp_path, monkeypatch) -> list:
    """The answer calls of a stubbed `answers generate`; cwd is ``tmp_path``, the runs root its ``results/``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    monkeypatch.delenv("DOKIMI_RESPONSE_CACHE", raising=False)
    return _stub_generate(monkeypatch, tmp_path)


def _run(monkeypatch, *argv: str) -> None:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    cli.main()


def _generate(*extra: str) -> list[str]:
    return ["answers", "generate", "--product", "Lib", "--questions", "q.json", "--concurrency", "1", *extra]


def _listed(run_dir: Path) -> set[tuple[str, str]]:
    """The artifacts run.json lists besides the plan and the result, which every run with a plan lists."""
    own = {("plan", "plan.v1.json"), ("result", "result.v1.json")}
    listed = {(a["kind"], a["path"]) for a in load_artifact("run", run_dir / "run.json")["artifacts"]}
    assert own <= listed
    return listed - own


def _cells(run_dir: Path) -> list[tuple[str, str]]:
    """Each planned cell's arm and result status."""
    plan = load_artifact("plan", run_dir / "plan.v1.json")
    result = load_artifact("result", run_dir / "result.v1.json")
    return [(c["arm"], r["status"]) for c, r in zip(plan["cells"], result["cells"], strict=True)]


def test_a_run_lands_in_one_directory_under_the_runs_root(calls, tmp_path, monkeypatch):
    """docs/run-directories.md: without --out, `answers generate` runs in `<runs root>/<run_id>`, with
    answers.v1.json listed in run.json and one cell per arm."""
    for run_id in ("run-a", "run-b"):
        monkeypatch.setenv("DOKIMI_RUN_ID", run_id)
        _run(monkeypatch, *_generate())

    assert sorted(p.name for p in (tmp_path / "results").iterdir()) == ["run-a", "run-b"]
    run_dir = tmp_path / "results" / "run-a"
    record = load_artifact("run", run_dir / "run.json")
    assert (record["status"], record["stop"], record["name"]) == ("complete", None, None)
    assert _listed(run_dir) == {("answers", "answers.v1.json")}  # the checkpoint is dropped once the file is saved
    assert _cells(run_dir) == [("baseline", "inconclusive"), ("docs", "inconclusive")]
    detail = load_artifact("result", run_dir / "result.v1.json")["cells"][0]["detail"]
    assert detail == "2 of 2 questions answered; " + answers._NO_VERDICT
    saved = load_artifact("answers", run_dir / "answers.v1.json")
    assert [a["question_id"] for a in saved["answers"]] == ["q1", "q2"] and len(calls) == 8  # two questions, two arms, two runs
    assert not (tmp_path / "answers").exists()  # the old default answers/<product>.json is not written


def test_the_plan_names_the_doc_source_and_the_answerer(calls, tmp_path, monkeypatch):
    """docs/run-directories.md: the plan's subjects are the arms (the docs arm by its doc source) and the answerer;
    a baseline-only run (`--doc-source none`) plans one cell."""
    _run(monkeypatch, *_generate("--out-dir", "with"))
    _run(monkeypatch, *_generate("--out-dir", "none", "--doc-source", "none"))

    plan = load_artifact("plan", tmp_path / "with" / "plan.v1.json")
    assert [s["id"] for s in plan["subjects"]] == ["baseline", "docs:context7", "answerer"]
    assert (plan["models"], plan["harnesses"], plan["grader"]["id"]) == ([f"{DEFAULT_ANSWER_PROVIDER}/{DEFAULT_ANSWER_MODEL}"], ["arms-runner"], "unjudged")
    result = load_artifact("result", tmp_path / "with" / "result.v1.json")
    assert [c["model"] for c in result["cells"]] == [c["model"] for c in plan["cells"]]  # one cell, one model
    assert [s["id"] for s in load_artifact("plan", tmp_path / "none" / "plan.v1.json")["subjects"]] == [
        "baseline", "answerer"]
    assert _cells(tmp_path / "none") == [("baseline", "inconclusive")]


def test_the_plan_pins_the_library_the_docs_arm_reads(calls, tmp_path, monkeypatch):
    """docs/run-directories.md: two `--context7-id`s are two plans, as the docs they query differ (#1918)."""
    monkeypatch.setattr(dokimi.mcp.factory, "resolve_library_id_for_product",
                        lambda product, client, explicit_id=None: explicit_id or "/lib/id")
    for out, library in (("a", "/docs/a"), ("b", "/docs/b"), ("a2", "/docs/a")):
        _run(monkeypatch, *_generate("--out-dir", out, "--context7-id", library))

    def digest(out: str) -> str:
        return load_artifact("result", tmp_path / out / "result.v1.json")["plan_digest"]

    assert digest("a") != digest("b") and digest("a") == digest("a2")
    fingerprints = [[s["fingerprint"] for s in load_artifact("plan", tmp_path / out / "plan.v1.json")["subjects"]]
                    for out in ("a", "b")]
    assert [x == y for x, y in zip(*fingerprints, strict=True)] == [True, False, True]  # only the docs arm moves


@pytest.mark.parametrize("flag", [("--top-k", "3", "7"), ("--rerank-threshold", "0", "1"),
                                  ("--retrieval-tokens", "500", "900")], ids=lambda f: f[0])
def test_the_plan_pins_the_retrieval_settings_of_the_docs_arm(calls, tmp_path, monkeypatch, flag):
    """docs/run-directories.md: other retrieval settings filter other docs, so they are another plan (#1918)."""
    name, one, other = flag
    for out, value in (("a", one), ("b", other), ("a2", one)):
        _run(monkeypatch, *_generate("--out-dir", out, name, value))

    def fingerprints(out: str) -> list[str]:
        return [s["fingerprint"] for s in load_artifact("plan", tmp_path / out / "plan.v1.json")["subjects"]]

    assert [x == y for x, y in zip(fingerprints("a"), fingerprints("b"), strict=True)] == [True, False, True]
    assert fingerprints("a") == fingerprints("a2")


def test_name_and_out_dir_name_the_directory(calls, tmp_path, monkeypatch):
    """docs/run-directories.md: `--out-dir DIR`, else `<runs root>/NAME` with `--name NAME`."""
    _run(monkeypatch, *_generate("--name", "nightly"))
    _run(monkeypatch, *_generate("--out-dir", "out"))

    assert load_artifact("run", tmp_path / "results" / "nightly" / "run.json")["name"] == "nightly"
    assert (tmp_path / "out" / "answers.v1.json").is_file()
    assert [p.name for p in (tmp_path / "results").iterdir()] == ["nightly"]


def test_out_writes_one_file_and_no_run_directory(calls, tmp_path, monkeypatch):
    """docs/run-directories.md: `--out FILE` writes the answers file there, as before, and no run directory."""
    _run(monkeypatch, *_generate("--out", "a.json"))

    assert [a["question_id"] for a in load_artifact("answers", tmp_path / "a.json")["answers"]] == ["q1", "q2"]
    assert not (tmp_path / "results").exists()


@pytest.mark.parametrize("argv, message", [
    (("--out", "a.json", "--name", "n"), "which --name names"),
    (("--out", "a.json", "--out-dir", "out"), "which --out-dir names"),
    (("--out-dir", "taken"), "already exists"),
    (("--name", "../x"), "run name '../x'"),
    (("--name", "n", "--out-dir", "out"), "give one of them"),
    (("--out-dir", "blocker/out"), "cannot make run directory"),
])
def test_a_refused_directory_is_refused_before_any_call(calls, tmp_path, monkeypatch, argv, message):
    """docs/run-directories.md: before any paid call `answers generate` refuses (exit 2) a directory that is not
    new or empty or cannot be made, a bad --name, --name with --out-dir, and --out with either."""
    (tmp_path / "taken").mkdir()
    (tmp_path / "taken" / "f").write_text("x", encoding="utf-8")
    (tmp_path / "blocker").write_text("x", encoding="utf-8")
    built = []
    monkeypatch.setattr(dokimi.mcp.factory, "create_doc_source_client", lambda source: built.append(source))
    with refusal() as out:
        _run(monkeypatch, *_generate(*argv))
    assert out.code == 2 and message in out.err
    assert calls == [] and built == []  # refused before the doc source is built, as arms run refuses it
    assert not (tmp_path / "out").exists() and not (tmp_path / "results").exists() and not (tmp_path / "a.json").exists()


@pytest.mark.parametrize("first, run_dir", [(("--name", "r1"), "results/r1"), (("--out-dir", "out"), "out")])
def test_out_never_replaces_the_answers_of_another_run(calls, tmp_path, monkeypatch, first, run_dir):
    """docs/run-directories.md "No clobbering": `--out` into a run's directory is refused (exit 2) before any
    call, as `arms run` refuses its --out, and that run's answers stay as they were."""
    _run(monkeypatch, *_generate(*first))
    kept = (tmp_path / run_dir / "answers.v1.json").read_bytes()
    calls.clear()
    monkeypatch.setenv("DOKIMI_RUN_ID", "second")
    with refusal() as out:
        _run(monkeypatch, *_generate("--out", f"elsewhere/../{run_dir}/answers.v1.json", "--model", "other"))
    assert out.code == 2 and "is in a run directory" in out.err
    assert calls == [] and (tmp_path / run_dir / "answers.v1.json").read_bytes() == kept

    _run(monkeypatch, *_generate("--out", "elsewhere/a.json"))  # a file outside every run is still written
    assert (tmp_path / "elsewhere" / "a.json").is_file()


def test_a_stopped_run_leaves_run_json_incomplete_the_answers_so_far_and_a_result(calls, tmp_path, monkeypatch):
    """docs/run-directories.md: "gets Ctrl-C (KeyboardInterrupt) | incomplete | interrupted | the cells left are
    not_run"; answers.v1.partial.json holds the answers so far."""
    def stop_at_the_second_question(**kwargs):
        calls.append(kwargs)
        if len(calls) == 3:
            raise KeyboardInterrupt
        return "answer", {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}

    monkeypatch.setattr(dokimi.eval.arm_runner, "llm_call_with_usage", stop_at_the_second_question)
    with pytest.raises(KeyboardInterrupt):
        _run(monkeypatch, *_generate("--out-dir", "out"))

    run_dir = tmp_path / "out"
    record = load_artifact("run", run_dir / "run.json")
    assert (record["status"], record["stop"]["reason"]) == ("incomplete", "interrupted")
    assert _cells(run_dir) == [("baseline", "not_run"), ("docs", "not_run")]
    assert load_artifact("result", run_dir / "result.v1.json")["cells"][0]["detail"] == (
        "the run stopped before this cell (interrupted)")
    assert _listed(run_dir) == {("arms", "answers.v1.partial.json")}
    partial = json.loads((run_dir / "answers.v1.partial.json").read_text(encoding="utf-8"))
    assert partial["partial"] == {"questions_requested": 2, "questions_recorded": 1}
    assert not (run_dir / "answers.v1.json").exists()


def test_a_run_wide_failure_is_an_infra_error_and_the_run_ends_incomplete(calls, tmp_path, monkeypatch):
    """docs/run-directories.md: "A run-wide failure exits 1 and the run ends incomplete by its cells, with no
    stop"; the answers file keeps the questions answered before it."""
    class UsageLimit(RuntimeError):
        run_wide = True

    def limit_at_the_second_question(**kwargs):
        calls.append(kwargs)
        if len(calls) == 3:
            raise UsageLimit("usage limit reached")
        return "answer", {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}

    monkeypatch.setattr(dokimi.eval.arm_runner, "llm_call_with_usage", limit_at_the_second_question)
    with refusal() as out:
        _run(monkeypatch, *_generate("--out-dir", "out"))

    run_dir = tmp_path / "out"
    record = load_artifact("run", run_dir / "run.json")
    assert (out.code, record["status"], record["stop"]) == (1, "incomplete", None)
    assert _cells(run_dir) == [("baseline", "infra_error"), ("docs", "infra_error")]
    assert _listed(run_dir) == {("answers", "answers.v1.json")}
    assert "stopped after 2 of 2 questions: usage limit reached" in out.err


def test_a_ragas_file_saved_in_the_run_is_listed(calls, tmp_path, monkeypatch):
    """docs/run-directories.md: `--ragas` saves its result beside the answers, in the run, and run.json lists it."""
    def ragas(answers_, output_path, args):
        from dokimi.artifacts import save_artifact

        save_artifact("ragas", {"metrics": {}, "per_question": []}, output_path.with_name("answers.v1_ragas.json"))

    monkeypatch.setattr(answers, "require_ragas", lambda: None)
    monkeypatch.setattr(answers, "run_ragas_eval", ragas)
    _run(monkeypatch, *_generate("--out-dir", "out", "--ragas"))

    assert _listed(tmp_path / "out") == {("answers", "answers.v1.json"), ("ragas", "answers.v1_ragas.json")}


def test_a_ragas_result_that_cannot_be_saved_ends_the_run_failed_with_its_answers(calls, tmp_path, monkeypatch):
    """docs/run-directories.md: "a RAGAS result it cannot save (exit 2) ends the run failed, with answers.v1.json
    and the cells' statuses kept"."""
    def refused(answers_, output_path, args):
        raise SystemExit(2)  # save_artifact_or_exit's exit for a ragas file it cannot write

    monkeypatch.setattr(answers, "require_ragas", lambda: None)
    monkeypatch.setattr(answers, "run_ragas_eval", refused)
    with refusal() as out:
        _run(monkeypatch, *_generate("--out-dir", "out", "--ragas"))

    record = load_artifact("run", tmp_path / "out" / "run.json")
    assert (out.code, record["status"], record["stop"]["reason"]) == (2, "failed", "error")
    assert _listed(tmp_path / "out") == {("answers", "answers.v1.json")}
    assert _cells(tmp_path / "out") == [("baseline", "inconclusive"), ("docs", "inconclusive")]


def test_runs_list_show_rm_and_export_treat_the_directory_as_one_run(calls, tmp_path, monkeypatch, capsysbinary):
    """docs/run-directories.md: artifacts "carry the run's envelope like any artifact, so runs list groups them,
    with run.json, as one run"; docs/runs.md: `runs export RUN` writes the bundle of one run."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-a")
    _run(monkeypatch, *_generate())
    monkeypatch.delenv("DOKIMI_RUN_ID")
    run_a = tmp_path / "results" / "run-a"
    written = sorted(p.relative_to(tmp_path / "results").as_posix() for p in run_a.glob("*.json"))
    capsysbinary.readouterr()

    _run(monkeypatch, "runs", "export", "run-a")
    with tarfile.open(fileobj=io.BytesIO(capsysbinary.readouterr().out)) as bundle:
        bundled = {Path(m.name).name for m in bundle.getmembers() if m.isfile()}
    assert bundled == {Path(p).name for p in written} | {"bundle.json"}  # the run's files and the bundle's manifest
    _run(monkeypatch, "runs", "list", "--json")
    assert [r["run_id"] for r in json.loads(capsysbinary.readouterr().out)["data"]["runs"]] == ["run-a"]
    _run(monkeypatch, "runs", "show", "run-a", "--json")
    assert sorted(a["path"] for a in json.loads(capsysbinary.readouterr().out)["data"]["artifacts"]) == written
    _run(monkeypatch, "runs", "rm", "run-a")
    assert list(run_a.iterdir()) == []


def test_eval_score_answers_run_reads_the_runs_answers(calls, tmp_path, monkeypatch, capsys):
    """docs/runs.md: `eval score pointwise --answers RUN` reads the run's answers, by its name too."""
    _run(monkeypatch, *_generate("--name", "nightly"))
    capsys.readouterr()

    _run(monkeypatch, "eval", "score", "pointwise", "--product", "Lib", "--answers", "nightly", "--dry-run")
    assert f"from {Path('results') / 'nightly' / 'answers.v1.json'}" in capsys.readouterr().out
