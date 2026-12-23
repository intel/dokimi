# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval score pointwise`, `reference`, `pairwise` and `checklist` write a run directory (#94 R2, R-6;
docs/run-directories.md)."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

import litellm
import pytest

import dokimi.eval.reference_run
from dokimi import cli
from dokimi.artifacts import load_artifact
from dokimi.commands import judge_reliability
from dokimi.eval import judge as judge_mod
from dokimi.eval.pairwise import PairwiseJudge
from tests.cli_refusal import refusal
from tests.conftest import JUDGE_REPLY_80

JUDGE = "amazon-bedrock/us.anthropic.x"
BINARY = {"answers": [{"question_id": "Q1", "question_text": "q", "question": "q",
                       "with_docs": {"answer": "yes", "doc_source": "x", "retrieved_docs": ["d"]},
                       "without_docs": {"answer": "no"}}]}
ARMS = {"baseline_arm": "baseline", "arms": ["baseline", "skill"], "library_name": "Lib", "answers": [
    {"question_id": "Q1", "question_text": "q", "arms": {"baseline": {"answer": "b"}, "skill": {"answer": "s"}}}]}
QUESTIONS = {"questions": [{"id": "Q1", "question": "q", "expected_topics": ["p"], "grading": {"checks": [
    {"type": "match", "values": ["yes"], "location": "any"}]}}]}


def _stub_pointwise(monkeypatch, stop: bool) -> None:
    def completion(**_):
        if stop:
            raise KeyboardInterrupt
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=JUDGE_REPLY_80))], usage=None)

    monkeypatch.setattr(litellm, "completion", completion)


def _stub_reference(monkeypatch, stop: bool) -> None:
    if stop:
        monkeypatch.setattr(dokimi.eval.reference_run, "score", _interrupt)


def _stub_pairwise(monkeypatch, stop: bool) -> None:
    judge = PairwiseJudge(ask=_interrupt if stop else (lambda prompt, **_: "TIE"))
    monkeypatch.setattr(judge_reliability, "pairwise_judge", lambda args: (judge, "fake"))


def _stub_checklist(monkeypatch, stop: bool) -> None:
    class FakeJudge:
        def __init__(self, **_):
            self.llm = SimpleNamespace(invoke=_interrupt if stop else (lambda prompt, **_: SimpleNamespace(content="YES")))

    monkeypatch.setattr(judge_mod, "Judge", FakeJudge)


def _interrupt(*_, **__):
    raise KeyboardInterrupt


#: leaf -> (its argv without the run flags, the stub of its judge, the artifact it lists, its answers file)
LEAVES: dict[str, tuple[list[str], Callable, tuple[str, str], dict]] = {
    "pointwise": (["--product", "Lib", "--answers", "answers.json", "--concurrency", "1", "--judge", JUDGE],
                  _stub_pointwise, ("eval", "eval.v1.json"), BINARY),
    "reference": (["--answers", "answers.json", "--questions", "q.json", "--no-judge"],
                  _stub_reference, ("eval", "eval.v1.json"), BINARY),
    "pairwise": (["--answers", "answers.json", "--concurrency", "1", "--judge", JUDGE],
                 _stub_pairwise, ("pairwise", "pairwise.v1.json"), ARMS),
    "checklist": (["--answers", "answers.json", "--questions", "q.json", "--concurrency", "1", "--judge", JUDGE],
                  _stub_checklist, ("checklist", "checklist.v1.json"), ARMS),
}


@pytest.fixture(params=sorted(LEAVES))
def leaf(request, tmp_path, monkeypatch) -> str:
    """One leaf, with its inputs in ``tmp_path`` (the cwd; the runs root is its ``results/``)."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    monkeypatch.delenv("DOKIMI_RUN_ID", raising=False)
    (tmp_path / "answers.json").write_text(json.dumps(LEAVES[request.param][3]), encoding="utf-8")
    (tmp_path / "q.json").write_text(json.dumps(QUESTIONS), encoding="utf-8")
    return request.param


def _run(monkeypatch, *argv: str) -> None:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    cli.main()


def _score(monkeypatch, leaf: str, *extra: str, stop: bool = False) -> None:
    argv, stub, _, _ = LEAVES[leaf]
    stub(monkeypatch, stop)
    _run(monkeypatch, "eval", "score", leaf, *argv, *extra)


def _listed(run_dir: Path) -> set[tuple[str, str]]:
    """The artifacts run.json lists besides the plan and the result."""
    own = {("plan", "plan.v1.json"), ("result", "result.v1.json")}
    listed = {(a["kind"], a["path"]) for a in load_artifact("run", run_dir / "run.json")["artifacts"]}
    assert own <= listed
    return listed - own


def _cells(run_dir: Path) -> list[tuple[str, str, str | None]]:
    """Each planned cell's arm, result status and detail."""
    plan = load_artifact("plan", run_dir / "plan.v1.json")
    result = load_artifact("result", run_dir / "result.v1.json")
    return [(c["arm"], r["status"], r["detail"]) for c, r in zip(plan["cells"], result["cells"], strict=True)]


def test_a_run_lands_in_one_directory_under_the_runs_root(leaf, tmp_path, monkeypatch):
    """docs/run-directories.md: without --out, each leaf runs in `<runs root>/<run_id>`, its artifact listed in
    run.json, one cell scored."""
    for run_id in ("run-a", "run-b"):
        monkeypatch.setenv("DOKIMI_RUN_ID", run_id)
        _score(monkeypatch, leaf)

    assert sorted(p.name for p in (tmp_path / "results").iterdir()) == ["run-a", "run-b"]
    run_dir = tmp_path / "results" / "run-a"
    record = load_artifact("run", run_dir / "run.json")
    assert (record["status"], record["stop"], record["name"]) == ("complete", None, None)
    assert _listed(run_dir) == {LEAVES[leaf][2]}
    [(arm, status, detail)] = _cells(run_dir)
    assert (arm, status) == (leaf, "inconclusive") and detail.endswith("; a score has no verdict of its own")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["answers.json", "q.json", "results"]  # no file beside the answers


def test_the_cell_says_what_was_scored(leaf, tmp_path, monkeypatch):
    """docs/run-directories.md: the cell's detail counts what the leaf scored; the model is the judge's."""
    _score(monkeypatch, leaf, "--out-dir", "out")

    detail = {"pointwise": "1 of 1 answers judged",
              "reference": "2 grades scored over 1 answers, 0 with no grading block",  # one per condition
              "pairwise": "1 arms with verdicts, 0 comparisons failed",
              "checklist": "2 arm answers scored over 1 questions"}[leaf]
    assert _cells(tmp_path / "out")[0][2] == f"{detail}; a score has no verdict of its own"
    result = load_artifact("result", tmp_path / "out" / "result.v1.json")
    assert result["cells"][0]["model"] == (None if leaf == "reference" else JUDGE)  # --no-judge calls no model


def test_name_and_out_dir_name_the_directory(leaf, tmp_path, monkeypatch):
    """docs/run-directories.md: `--out-dir DIR`, else `<runs root>/NAME` with `--name NAME`."""
    _score(monkeypatch, leaf, "--name", "nightly")
    _score(monkeypatch, leaf, "--out-dir", "out")

    assert load_artifact("run", tmp_path / "results" / "nightly" / "run.json")["name"] == "nightly"
    assert (tmp_path / "out" / LEAVES[leaf][2][1]).is_file()
    assert [p.name for p in (tmp_path / "results").iterdir()] == ["nightly"]


def test_out_writes_one_file_and_no_run_directory(leaf, tmp_path, monkeypatch):
    """docs/run-directories.md: `--out FILE` writes the leaf's file there, as before, and no run directory."""
    _score(monkeypatch, leaf, "--out", "s.json")

    kind = LEAVES[leaf][2][0]
    assert load_artifact(kind, tmp_path / "s.json")["schema_version"] == f"{kind}.v1"
    assert not (tmp_path / "results").exists()


@pytest.mark.parametrize("argv, message", [
    (("--out", "s.json", "--name", "n"), "--out s.json writes one"),
    (("--out", "s.json", "--out-dir", "d"), "--out s.json writes one"),
    (("--name", "n", "--out-dir", "d"), "give one of them"),
    (("--name", "../up"), "run name '../up'"),
    (("--out-dir", "taken"), "taken"),
])
def test_a_refused_directory_is_refused_before_any_call(leaf, tmp_path, monkeypatch, argv, message):
    """docs/run-directories.md: a taken directory, a bad --name, --name with --out-dir, and --out with either
    are refused (exit 2) before any judge call, and nothing is written: before the answers are read, too."""
    (tmp_path / "taken").mkdir()
    (tmp_path / "taken" / "f").write_text("x", encoding="utf-8")
    with refusal() as out:
        _score(monkeypatch, leaf, *argv, "--answers", "missing.json", stop=True)  # a judge call: KeyboardInterrupt

    assert out.code == 2 and message in out.err
    assert not (tmp_path / "results").exists() and not (tmp_path / "s.json").exists()


def test_a_stopped_run_leaves_run_json_incomplete_and_a_result(leaf, tmp_path, monkeypatch):
    """docs/run-directories.md: "gets Ctrl-C (KeyboardInterrupt) | incomplete | interrupted | the cells left are
    not_run"."""
    with pytest.raises(KeyboardInterrupt):
        _score(monkeypatch, leaf, "--out-dir", "out", stop=True)

    record = load_artifact("run", tmp_path / "out" / "run.json")
    assert (record["status"], record["stop"]["reason"]) == ("incomplete", "interrupted")
    assert _cells(tmp_path / "out") == [(leaf, "not_run", "the run stopped before this cell (interrupted)")]


@pytest.mark.parametrize("name", ["pairwise", "checklist"])
def test_a_stop_in_the_sampling_probe_leaves_an_incomplete_run(name, tmp_path, monkeypatch):
    """The --judge-temperature probe is a paid call, so it runs in the run: a Ctrl-C there leaves the run
    incomplete with the cell not_run, as a stop in the judging does."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    (tmp_path / "answers.json").write_text(json.dumps(ARMS), encoding="utf-8")
    (tmp_path / "q.json").write_text(json.dumps(QUESTIONS), encoding="utf-8")
    probed = []

    def probe(*args):
        probed.append(args)
        raise KeyboardInterrupt

    monkeypatch.setattr("dokimi.eval.arms_run.probe_sampling", probe)
    with pytest.raises(KeyboardInterrupt):
        _run(monkeypatch, "eval", "score", name, *LEAVES[name][0], "--judge-temperature", "0.3", "--out-dir", "out")

    assert probed == [("us.anthropic.x", "amazon-bedrock", 0.3, None)]
    record = load_artifact("run", tmp_path / "out" / "run.json")
    assert (record["status"], record["stop"]["reason"]) == ("incomplete", "interrupted")
    assert _cells(tmp_path / "out") == [(name, "not_run", "the run stopped before this cell (interrupted)")]


@pytest.mark.parametrize("name", ["pairwise", "checklist"])
def test_a_sampling_probe_the_judge_rejects_is_an_infra_error_with_its_reason(name, tmp_path, monkeypatch):
    """docs/run-directories.md: a probe the judge rejects exits 1 with the cell infra_error, its detail the
    judge's error, so the run ends incomplete by its cells, with no stop."""
    from dokimi.eval.arms_run import ProbeError

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    (tmp_path / "answers.json").write_text(json.dumps(ARMS), encoding="utf-8")
    (tmp_path / "q.json").write_text(json.dumps(QUESTIONS), encoding="utf-8")

    def probe(*_):
        raise ProbeError("only temperature=1 is supported")

    monkeypatch.setattr("dokimi.eval.arms_run.probe_sampling", probe)
    with pytest.raises(SystemExit) as exited:
        _run(monkeypatch, "eval", "score", name, *LEAVES[name][0], "--judge-temperature", "0.3", "--out-dir", "out")

    assert exited.value.code == 1
    record = load_artifact("run", tmp_path / "out" / "run.json")
    assert (record["status"], record["stop"]) == ("incomplete", None)
    assert _cells(tmp_path / "out") == [(name, "infra_error", "--judge-temperature 0.3 is rejected by judge "
                                         "amazon-bedrock/us.anthropic.x: only temperature=1 is supported")]


def test_a_pairwise_run_whose_every_comparison_failed_is_an_infra_error(tmp_path, monkeypatch):
    """docs/run-directories.md: every comparison failed exits 1, the cell is infra_error and the run ends
    incomplete by its cells, with the errors in pairwise.v1.json."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "answers.json").write_text(json.dumps(ARMS), encoding="utf-8")
    judge = PairwiseJudge(ask=lambda prompt, **_: "no idea")
    monkeypatch.setattr(judge_reliability, "pairwise_judge", lambda args: (judge, "fake"))
    with refusal() as out:
        _run(monkeypatch, "eval", "score", "pairwise", "--answers", "answers.json", "--out-dir", "out")

    record = load_artifact("run", tmp_path / "out" / "run.json")
    assert (out.code, record["status"], record["stop"]) == (1, "incomplete", None)
    assert _cells(tmp_path / "out") == [("pairwise", "infra_error", "0 arms with verdicts, 1 comparisons failed")]
    assert load_artifact("pairwise", tmp_path / "out" / "pairwise.v1.json")["errors"]


def test_the_plan_pins_the_answers_and_the_scorer_settings(tmp_path, monkeypatch):
    """docs/run-directories.md: other answers, or another --judge-temperature or escalation judge, is another
    plan; the same inputs and settings are the same plan."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "answers.json").write_text(json.dumps(ARMS), encoding="utf-8")
    _stub_pairwise(monkeypatch, stop=False)
    runs = {"a": (), "a2": (), "warm": ("--judge-temperature", "0.5"),
            "escalated": ("--escalate-model", "m", "--escalate-provider", "openai")}
    for out, extra in runs.items():
        _run(monkeypatch, "eval", "score", "pairwise", "--answers", "answers.json", "--judge", JUDGE, "--out-dir", out,
             *extra)
    (tmp_path / "answers.json").write_text(json.dumps({**ARMS, "library_name": "Other"}), encoding="utf-8")
    _run(monkeypatch, "eval", "score", "pairwise", "--answers", "answers.json", "--product", "Lib", "--judge", JUDGE,
         "--out-dir", "edited")

    def digest(out: str) -> str:
        return load_artifact("result", tmp_path / out / "result.v1.json")["plan_digest"]

    assert digest("a") == digest("a2")
    assert len({digest(out) for out in ("a", "warm", "escalated", "edited")}) == 4
    plan = load_artifact("plan", tmp_path / "a" / "plan.v1.json")
    assert [s["id"] for s in plan["subjects"]] == ["--answers answers.json", "scorer"]
    [judge] = plan["models"]
    assert (plan["harnesses"], plan["grader"]["id"], plan["varied_variable"]) == (
        ["eval score pairwise"], f"pairwise:{judge}", "none")  # one cell varies nothing, as repo scan's


def test_runs_list_show_rm_and_export_treat_the_directory_as_one_run(leaf, tmp_path, monkeypatch, capsysbinary):
    """docs/run-directories.md: artifacts carry the run's envelope, so runs list groups them, with run.json, as one
    run; docs/runs.md: `runs export RUN` writes the bundle of one run."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-a")
    _score(monkeypatch, leaf)
    monkeypatch.delenv("DOKIMI_RUN_ID")
    run_a = tmp_path / "results" / "run-a"
    written = sorted(p.relative_to(tmp_path / "results").as_posix() for p in run_a.glob("*.json"))
    capsysbinary.readouterr()

    _run(monkeypatch, "runs", "export", "run-a")
    with tarfile.open(fileobj=io.BytesIO(capsysbinary.readouterr().out)) as bundle:
        bundled = {Path(m.name).name for m in bundle.getmembers() if m.isfile()}
    assert {Path(p).name for p in written} | {"bundle.json"} <= bundled
    _run(monkeypatch, "runs", "list", "--json")
    assert [r["run_id"] for r in json.loads(capsysbinary.readouterr().out)["data"]["runs"]] == ["run-a"]
    _run(monkeypatch, "runs", "show", "run-a", "--json")
    assert sorted(a["path"] for a in json.loads(capsysbinary.readouterr().out)["data"]["artifacts"]) == written
    _run(monkeypatch, "runs", "rm", "run-a")
    assert list(run_a.iterdir()) == []


def test_a_run_reads_back_as_the_eval_it_wrote(tmp_path, monkeypatch):
    """docs/runs.md: `report eval --eval RUN` reads the eval.v1.json of a pointwise run, by its name too."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    (tmp_path / "answers.json").write_text(json.dumps(BINARY), encoding="utf-8")
    _score(monkeypatch, "pointwise", "--name", "nightly")

    _run(monkeypatch, "report", "eval", "--product", "Lib", "--eval", "nightly", "--out", "r.md")
    assert "questions improved with context (0/1)" in (tmp_path / "r.md").read_text(encoding="utf-8")  # its one question


@pytest.mark.parametrize("kind", ["eval", "pairwise", "checklist"])
def test_resolve_finds_each_leafs_artifact_in_its_run(tmp_path, monkeypatch, kind):
    """docs/runs.md: a run's directory, run_id or name resolves to the artifact of the kind a reader asks for."""
    from dokimi.runs.resolve import resolve

    leaf = {"eval": "reference", "pairwise": "pairwise", "checklist": "checklist"}[kind]
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    (tmp_path / "answers.json").write_text(json.dumps(LEAVES[leaf][3]), encoding="utf-8")
    (tmp_path / "q.json").write_text(json.dumps(QUESTIONS), encoding="utf-8")
    _score(monkeypatch, leaf, "--name", "nightly")

    assert resolve("nightly", kind, flag="--x") == str(Path("results") / "nightly" / f"{kind}.v1.json")


def test_a_stopped_pointwise_run_keeps_and_lists_the_evaluations_so_far(tmp_path, monkeypatch):
    """docs/run-directories.md: "`pointwise` keeps the evaluations so far in `eval.v1.json`, which `run.json`
    lists"."""
    monkeypatch.chdir(tmp_path)
    second = {**BINARY["answers"][0], "question_id": "Q2"}
    (tmp_path / "answers.json").write_text(json.dumps({"answers": [*BINARY["answers"], second]}), encoding="utf-8")
    calls = []

    def completion(**_):
        calls.append(1)
        if len(calls) == 3:  # the first question's two answers are judged
            raise KeyboardInterrupt
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=JUDGE_REPLY_80))], usage=None)

    monkeypatch.setattr(litellm, "completion", completion)
    with pytest.raises(KeyboardInterrupt):
        _run(monkeypatch, "eval", "score", "pointwise", *LEAVES["pointwise"][0], "--out-dir", "out")

    assert load_artifact("run", tmp_path / "out" / "run.json")["status"] == "incomplete"
    assert _listed(tmp_path / "out") == {("eval", "eval.v1.json")}
    saved = load_artifact("eval", tmp_path / "out" / "eval.v1.json")["evaluations"]
    assert [e["question_id"] for e in saved] == ["Q1"]


def _unscored_pointwise(monkeypatch, tmp_path) -> None:
    """An answer-error record: no side has a text to judge, so the row has no error and no score."""
    errored = {"answers": [{"question_id": "Q1", "question_text": "q", "question": "q", "error": "timeout",
                            "with_docs": {"answer": ""}, "without_docs": {"answer": ""}}]}
    (tmp_path / "answers.json").write_text(json.dumps(errored), encoding="utf-8")
    _stub_pointwise(monkeypatch, stop=False)


def _unscored_reference(monkeypatch, tmp_path) -> None:
    """Only a `judge` check, under --no-judge: every grade is unscored."""
    only_judge = {"questions": [{"id": "Q1", "question": "q", "grading": {"checks": [
        {"type": "judge", "criterion": "polite"}]}}]}
    (tmp_path / "q.json").write_text(json.dumps(only_judge), encoding="utf-8")


def _unscored_checklist(monkeypatch, tmp_path) -> None:
    """Every judge call fails: check_answer leaves each point unscored, so no arm answer has a coverage."""
    def invoke(prompt, **_):
        raise RuntimeError("bad key")

    class FakeJudge:
        def __init__(self, **_):
            self.llm = SimpleNamespace(invoke=invoke)

    monkeypatch.setattr(judge_mod, "Judge", FakeJudge)


@pytest.mark.parametrize("name, unscored, detail, code", [
    ("pointwise", _unscored_pointwise, "0 of 1 answers judged", None),
    ("reference", _unscored_reference, "0 grades scored over 1 answers, 0 with no grading block", None),
    ("checklist", _unscored_checklist, "0 arm answers scored over 1 questions", 1),  # every call failed
])
def test_a_run_where_nothing_got_a_score_is_an_infra_error(tmp_path, monkeypatch, name, unscored, detail, code):
    """docs/run-directories.md: the cell is `infra_error` when nothing got a score, so the run ends incomplete
    by its cell; the leaf's file is still saved and listed."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    (tmp_path / "answers.json").write_text(json.dumps(LEAVES[name][3]), encoding="utf-8")
    (tmp_path / "q.json").write_text(json.dumps(QUESTIONS), encoding="utf-8")
    unscored(monkeypatch, tmp_path)  # may replace an input
    try:
        _run(monkeypatch, "eval", "score", name, *LEAVES[name][0], "--out-dir", "out")
        stopped = None
    except SystemExit as stop:
        stopped = stop.code
    assert stopped == code

    record = load_artifact("run", tmp_path / "out" / "run.json")
    assert (record["status"], record["stop"]) == ("incomplete", None)
    assert _cells(tmp_path / "out") == [(name, "infra_error", detail)]
    assert _listed(tmp_path / "out") == {LEAVES[name][2]}


@pytest.mark.parametrize("name, message", [
    ("reference", "no answered question has a grading block"),
    ("pairwise", "no question has both a `baseline` answer and another arm's"),
    ("checklist", "no question in the answers file has expected_topics"),
])
def test_an_input_with_nothing_to_score_is_refused_before_the_run_directory(tmp_path, monkeypatch, name, message):
    """An input refusal that needs no judge call (exit 2) leaves no run directory, so a rerun with the same
    --name after the input is fixed is not refused as taken."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    skill_only = {**ARMS, "answers": [{"question_id": "Q1", "question_text": "q", "arms": {"skill": {"answer": "s"}}}]}
    other_id = {"questions": [{**QUESTIONS["questions"][0], "id": "Q9"}]}  # no question of the answers has a check
    (tmp_path / "answers.json").write_text(json.dumps(skill_only if name == "pairwise" else LEAVES[name][3]),
                                           encoding="utf-8")
    (tmp_path / "q.json").write_text(json.dumps(other_id), encoding="utf-8")
    with refusal() as out:
        _score(monkeypatch, name, "--name", "exp1", stop=True)  # a judge call: KeyboardInterrupt

    assert out.code == 2 and message in out.err
    assert not (tmp_path / "results").exists()


def test_an_empty_product_falls_back_on_the_answers_file_for_the_task(tmp_path, monkeypatch):
    """plan.v1 needs a task: `eval score pointwise --product ''` plans the answers file's library, else its name,
    as the other leaves do, instead of a schema error."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "answers.json").write_text(json.dumps(BINARY), encoding="utf-8")
    _stub_pointwise(monkeypatch, stop=False)
    _run(monkeypatch, "eval", "score", "pointwise", "--product", "", "--answers", "answers.json", "--judge", JUDGE,
         "--out-dir", "out")

    assert [c["task"] for c in load_artifact("plan", tmp_path / "out" / "plan.v1.json")["cells"]] == ["answers"]
    assert load_artifact("run", tmp_path / "out" / "run.json")["status"] == "complete"
