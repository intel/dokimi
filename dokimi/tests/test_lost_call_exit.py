# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A paid command that lost a model call saves what it has and exits 1 (#2387; docs/quickstart.md, "Exit codes").

None of these commands takes ``--max-usd``. The model is faked through ``llm.use_adapter``.
"""

from __future__ import annotations

import json
import random
import re
from pathlib import Path

import pytest

from dokimi import llm
from dokimi.artifacts import load_artifact
from dokimi.commands import lost_calls
from dokimi.eval.call_counts import Calls, judge_calls
from dokimi.metrics.usage import UsageRecord
from dokimi.orchestrator import pipeline as pipeline_mod
from tests import lost_call_commands as commands
from tests.lost_call_commands import asks, drive, every_call, one_answer


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    commands.isolate(monkeypatch, tmp_path)


def _line(err: str) -> str:
    return err.strip().splitlines()[-1]


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _errors(answers: Path, condition: str) -> list[bool]:
    """Per question of an ``answers.v1`` file, whether ``condition`` has no answer: the row then names the error."""
    rows = _read(answers)["answers"]
    assert all(("generation_failed: boom" in (row.get("error") or "")) == (row[condition] is None) for row in rows)
    return [row[condition] is None for row in rows]


def _status(tmp: Path) -> str:
    (run_json,) = (tmp / "runs").glob("*/run.json")
    return _read(run_json)["status"]


#: The answers file each command saves, and the calls of one run of it when none is lost.
SAVED = {
    "answers generate": ("answers.json", 3),
    "evaluate": ("work/answers/lib.json", 12),
    "benchmark run": ("work/answers/lib.json", 12),
    "benchmark batch": ("work/lib_final/answers/lib.json", 12),
}


@pytest.mark.parametrize("name", SAVED)
def test_one_lost_answer_call_of_several_exits_1_after_the_answers_are_saved(name, tmp_path, monkeypatch, capsys):
    code, out, err = drive(monkeypatch, capsys, commands.COMMANDS[name](tmp_path), lost=one_answer)

    path, calls = SAVED[name]
    # the judge is not asked about the answer that was lost: one call fewer to count
    counted = calls if name == "answers generate" else calls - 1
    assert code == 1, err
    assert _line(err).startswith(f"1 of {counted} model call(s) failed; the result is in "), err
    assert _errors(tmp_path / path, "without_docs") == [True, False, False]
    assert "completed successfully" not in out and "Done:" not in out, out
    assert name != "answers generate" or "Saved answers to" in out, out


@pytest.mark.parametrize("name", SAVED)
def test_every_answer_call_lost_exits_1_after_the_answers_are_saved(name, tmp_path, monkeypatch, capsys):
    code, _out, err = drive(monkeypatch, capsys, commands.COMMANDS[name](tmp_path), lost=every_call)

    path, calls = SAVED[name]
    answered = calls if name == "answers generate" else calls // 2  # nothing is left for the judge
    assert code == 1, err
    assert _line(err).startswith(f"all {answered} model call(s) failed; the result is in "), err
    assert _errors(tmp_path / path, "without_docs") == [True, True, True]


@pytest.mark.parametrize("name", SAVED)
def test_a_run_that_lost_no_call_exits_0_with_no_line(name, tmp_path, monkeypatch, capsys):
    seen: list[str] = []

    def once(request: llm.Request) -> bool:  # a rate limit the retry absorbs
        prompt = llm.prompt_text(request)
        first = not seen
        seen.append(prompt)
        if first:
            raise type("RateLimitError", (Exception,), {})("429")
        return False

    code, _out, err = drive(monkeypatch, capsys, commands.COMMANDS[name](tmp_path), lost=once)

    assert code == 0, err
    assert "model call(s) failed" not in err and seen.count(seen[0]) == 2, err
    assert _errors(tmp_path / SAVED[name][0], "without_docs") == [False, False, False]


#: The fields of a saved file that differ between any two runs.
_VOLATILE = re.compile(r'"(generated_at|evaluated_at|elapsed_sec|latency_sec|run_id|duration_ms)": [^,\n}]+')


def _saved_by(name: str, root: Path, monkeypatch, capsys) -> tuple[int, str]:
    """The exit code of a run under ``root`` that lost one answer, and its saved answers, its paths taken out."""
    root.mkdir()
    commands.isolate(monkeypatch, root)
    code = drive(monkeypatch, capsys, commands.COMMANDS[name](root), lost=one_answer)[0]
    return code, _VOLATILE.sub("", (root / SAVED[name][0]).read_text(encoding="utf-8")).replace(str(root), "")


@pytest.mark.parametrize("name", SAVED)
def test_the_saved_answers_are_those_of_a_run_that_did_not_exit(name, tmp_path, monkeypatch, capsys):
    code, saved = _saved_by(name, tmp_path / "a", monkeypatch, capsys)
    monkeypatch.setattr(lost_calls, "exit_if_lost", lambda *args: None)

    assert code == 1 and _saved_by(name, tmp_path / "b", monkeypatch, capsys) == (0, saved)


def test_answers_generate_in_a_run_directory_ends_it_as_its_cells_say(tmp_path, monkeypatch, capsys):
    argv = commands.answers_generate(tmp_path)[:-2]  # no --out: a run directory

    code, out, err = drive(monkeypatch, capsys, argv, lost=every_call)

    (run_json,) = (tmp_path / "runs").glob("*/run.json")
    assert code == 1 and _line(err).endswith(f"{run_json.parent / 'answers.v1.json'}, so this exits 1"), err
    assert _status(tmp_path) == "incomplete"  # both cells infra_error, as before the exit
    assert "OK Run directory" in out


def test_an_empty_reply_is_a_lost_call(tmp_path, monkeypatch, capsys):
    code, _out, err = drive(monkeypatch, capsys, commands.answers_generate(tmp_path), text=lambda _request: "  ")

    assert code == 1 and _line(err).startswith("all 3 model call(s) failed"), err


@pytest.mark.parametrize("name", ["evaluate", "benchmark run", "benchmark batch"])
def test_an_answer_the_judge_gave_no_score_is_a_lost_call(name, tmp_path, monkeypatch, capsys):
    """The judge is asked about all six answers; its call on one answer of question 2 is lost."""
    first: list[str] = []

    def one_judge_call(request: llm.Request) -> bool:
        prompt = llm.prompt_text(request)
        if "actionability" in prompt and "split loop 2 " in prompt and not first:
            first.append(prompt)
        return prompt in first

    code, _out, err = drive(monkeypatch, capsys, commands.COMMANDS[name](tmp_path), lost=one_judge_call)

    assert code == 1 and _line(err).startswith("1 of 12 model call(s) failed"), err
    evaluation = tmp_path / SAVED[name][0].replace("answers/", "eval/")
    rows = _read(evaluation)["evaluations"]
    assert sum((rows[1][arm] or {}).get("aggregate") is None for arm in ("with_docs", "without_docs")) == 1


def test_a_failed_retrieval_is_no_model_call(tmp_path, monkeypatch, capsys):
    def no_docs(*args, **kwargs):
        raise RuntimeError("the doc source is down")

    monkeypatch.setattr("dokimi.treatments.arms.DocTreatment.prepare", no_docs)

    code, _out, err = drive(monkeypatch, capsys, commands.evaluate(tmp_path))

    assert code == 0 and "model call(s) failed" not in err, err
    rows = _read(tmp_path / "work" / "answers" / "lib.json")["answers"]
    assert all(row["with_docs"] is None and "docs: prepare_failed:" in row["error"] for row in rows), rows


def _personas(monkeypatch) -> None:
    """Two personas, no embedding call for deduplication; the questions are generated by the model."""
    personas = {"personas": [{"id": f"p{i}", "name": name, "skill_level": "advanced"}
                             for i, name in enumerate(("Ada", "Bo"), 1)]}
    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "_discover_personas", lambda self: personas)
    monkeypatch.setattr("dokimi.questions.QuestionValidator._deduplicate",
                        lambda self, qs, protect=None: (qs, []))


def test_a_lost_generation_call_of_evaluate_from_personas_exits_1(tmp_path, monkeypatch, capsys):
    _personas(monkeypatch)
    argv = commands.evaluate(tmp_path)
    at = argv.index("--questions-root")
    del argv[at:at + 2]

    code, _out, err = drive(monkeypatch, capsys, argv, lost=asks("Persona: Ada", "Topic: parallel_for"))

    assert code == 1 and re.match(r"1 of \d+ model call\(s\) failed", _line(err)), err
    questions = _read(tmp_path / "work" / "questions" / "lib.json")["questions"]
    assert questions and not any("Ada use parallel_for" in q["question"] for q in questions)


def test_a_lost_doc_chunk_call_of_the_hybrid_generation_is_counted(tmp_path, monkeypatch):
    from dokimi.questions.chunk_gen import ChunkBasedQuestionGenerator

    page = "\n\n".join(f"Section {i}. " + "Split the loop over threads. " * 60 for i in range(6))
    monkeypatch.setattr("dokimi.questions.chunk_gen._fetch_url", lambda url: page)
    calls: list[llm.Request] = []

    def model(request: llm.Request) -> llm.Reply:
        calls.append(request)
        if len(calls) == 1:
            raise RuntimeError("boom")
        usage = UsageRecord(prompt_tokens=10, completion_tokens=5, total_tokens=15, cost_usd=0.0,
                            model=request.model, provider=request.provider)
        return llm.Reply(text='["a?", "b?"]', usage=usage, finish_reason="stop")

    with llm.use_adapter(model):
        made = ChunkBasedQuestionGenerator(model="m", provider="openai").generate("lib", "http://x", 6)

    assert (made.failed_calls, made.kept_calls) == (1, len(calls) - 1) and made.kept_calls, made


def test_the_reps_of_benchmark_run_count_together(tmp_path, monkeypatch, capsys):
    lost_in_rep_1: list[llm.Request] = []

    def first_time(request: llm.Request) -> bool:
        if one_answer(request) and not lost_in_rep_1:
            lost_in_rep_1.append(request)
        return any(request is seen for seen in lost_in_rep_1)  # by object: rep 2 sends an equal request

    code, out, err = drive(monkeypatch, capsys, [*commands.benchmark_run(tmp_path), "--reps", "2"], lost=first_time)

    (run_json,) = (tmp_path / "runs").glob("*/run.json")
    assert code == 1 and "Done:" not in out, out
    assert _line(err) == f"1 of 23 model call(s) failed; the result is in {run_json.parent}, so this exits 1"
    assert _status(tmp_path) == "complete"


#: Of each command that writes ``arms.v1`` files: the file holding its cells, the report its line names, and the
#: answer calls of one run of it (three questions, two arms).
ARMS = {
    "arms run": ("run/arms.v1.json", "arms.v1.json", 6),
    "arms matrix-run": ("run/cells/c1.json", "matrix-rollup.json", 6),
    "subjects run": ("run/lib/cells/cell-a.json", "subject_scorecard.v2.json", 6),
}


def _cell_errors(arms: Path) -> list[str]:
    return [cell["error"] for row in _read(arms)["answers"] for cell in row["arms"].values() if cell.get("error")]


def _first(wanted) -> "object":
    """A selector that picks the first request ``wanted`` does, and its retries (by object: a later run's
    request is equal)."""
    picked: list[llm.Request] = []

    def lost(request: llm.Request) -> bool:
        if not picked and wanted(request):
            picked.append(request)
        return any(request is seen for seen in picked)

    return lost


def _judge_call(request: llm.Request) -> bool:
    return "actionability" in llm.prompt_text(request)


@pytest.mark.parametrize("name", ARMS)
def test_one_lost_answer_call_of_an_arms_run_exits_1_after_the_run_is_saved(name, tmp_path, monkeypatch, capsys):
    code, _out, err = drive(monkeypatch, capsys, commands.COMMANDS[name](tmp_path), lost=_first(one_answer))

    cells, report, calls = ARMS[name]
    assert code == 1, err
    assert _line(err).startswith(f"1 of {calls} model call(s) failed; the result is in "), err
    assert _line(err).endswith(f"{report}, so this exits 1"), err
    assert _cell_errors(tmp_path / cells) == ["generation_failed: boom"]


@pytest.mark.parametrize("name", ARMS)
def test_every_answer_call_of_an_arms_run_lost_exits_1(name, tmp_path, monkeypatch, capsys):
    code, _out, err = drive(monkeypatch, capsys, commands.COMMANDS[name](tmp_path), lost=every_call)

    cells, _report, calls = ARMS[name]
    assert code == 1, err
    assert _line(err).startswith(f"all {calls} model call(s) failed; the result is in "), err
    assert len(_cell_errors(tmp_path / cells)) == calls


@pytest.mark.parametrize("name", ARMS)
def test_an_arms_run_that_lost_no_call_exits_0_with_no_line(name, tmp_path, monkeypatch, capsys):
    seen: list[str] = []

    def once(request: llm.Request) -> bool:  # a rate limit the retry absorbs
        prompt = llm.prompt_text(request)
        first = not seen
        seen.append(prompt)
        if first:
            raise type("RateLimitError", (Exception,), {})("429")
        return False

    code, _out, err = drive(monkeypatch, capsys, commands.COMMANDS[name](tmp_path), lost=once)

    assert code == 0, err
    assert "model call(s) failed" not in err and len(seen) == ARMS[name][2] + 1, err  # the one retry
    assert _cell_errors(tmp_path / ARMS[name][0]) == []


@pytest.mark.parametrize("name", ARMS)
def test_the_saved_arms_are_those_of_a_run_that_did_not_exit(name, tmp_path, monkeypatch, capsys):
    def saved_by(root: Path) -> tuple[int, str]:
        root.mkdir()
        commands.isolate(monkeypatch, root)
        code = drive(monkeypatch, capsys, commands.COMMANDS[name](root), lost=_first(one_answer))[0]
        return code, _VOLATILE.sub("", (root / ARMS[name][0]).read_text(encoding="utf-8")).replace(str(root), "")

    code, saved = saved_by(tmp_path / "a")
    monkeypatch.setattr(lost_calls, "exit_if_lost", lambda *args: None)

    assert code == 1 and saved_by(tmp_path / "b") == (0, saved)


@pytest.mark.parametrize("name", ["arms run", "arms matrix-run"])
def test_a_judge_call_of_an_arms_run_lost_exits_1(name, tmp_path, monkeypatch, capsys):
    argv = commands.judged(commands.COMMANDS[name](tmp_path))

    code, _out, err = drive(monkeypatch, capsys, argv, lost=_first(_judge_call))

    assert code == 1 and _line(err).startswith("1 of 12 model call(s) failed"), err
    rows = _read(tmp_path / ARMS[name][0])["evaluations"]
    assert [s.get("aggregate") for row in rows for s in row["scores"].values()].count(None) == 1


@pytest.mark.parametrize("name", ["arms run", "arms matrix-run"])
def test_a_lost_answer_of_a_judged_arms_run_is_not_counted_again_as_a_judge_call(name, tmp_path, monkeypatch, capsys):
    argv = commands.judged(commands.COMMANDS[name](tmp_path))

    code, _out, err = drive(monkeypatch, capsys, argv, lost=_first(one_answer))

    assert code == 1 and _line(err).startswith("1 of 11 model call(s) failed"), err


def test_the_cells_of_matrix_run_count_together(tmp_path, monkeypatch, capsys):
    argv = commands.arms_matrix_run(tmp_path, ("c1", "c2"))

    code, _out, err = drive(monkeypatch, capsys, argv, lost=_first(one_answer))

    assert code == 1 and _line(err).startswith("1 of 12 model call(s) failed"), err


def test_a_lost_judge_call_of_subjects_run_exits_1(tmp_path, monkeypatch, capsys):
    argv = commands.judged(commands.subjects_run(tmp_path))

    code, _out, err = drive(monkeypatch, capsys, argv, lost=_first(_judge_call))

    assert code == 1 and _line(err).startswith("1 of 12 model call(s) failed"), err


def test_the_reps_of_arms_run_count_together(tmp_path, monkeypatch, capsys):
    argv = [*commands.judged(commands.arms_run(tmp_path)), "--reps", "2"]

    code, out, err = drive(monkeypatch, capsys, argv, lost=_first(one_answer))

    assert code == 1 and "OK Saved pooled comparison" in out, err
    assert _line(err).startswith("1 of 23 model call(s) failed"), err
    assert _line(err).endswith(f"{tmp_path / 'run' / 'arms_reps.v1.json'}, so this exits 1"), err
    assert len(_cell_errors(tmp_path / "run" / "arms.v1.rep1.json")) == 1
    assert _cell_errors(tmp_path / "run" / "arms.v1.rep2.json") == []


def test_resuming_a_stopped_run_that_lost_a_call_answers_again_and_exits_0(tmp_path, monkeypatch, capsys):
    """A run-wide stop keeps its own message and a partial file; a run that only lost calls drops that file."""
    argv = commands.arms_run(tmp_path)

    def signed_out(request: llm.Request) -> bool:
        if "split loop 2 " in llm.prompt_text(request):
            raise type("SignedOut", (Exception,), {"run_wide": True})("not signed in")
        return False

    code, _out, err = drive(monkeypatch, capsys, argv, lost=signed_out)
    assert code == 1 and _line(err).startswith("Error running arms: stopped after 2 of 3 questions"), err
    assert "model call(s) failed" not in err, err
    partial = tmp_path / "run" / "arms.v1.partial.json"
    asked: list[str] = []

    def record(request: llm.Request) -> bool:
        asked.append(llm.prompt_text(request))
        return False

    resumed = [*argv[:-1], str(tmp_path / "again"), "--resume-from", str(partial)]
    code, _out, err = drive(monkeypatch, capsys, resumed, lost=record)

    assert code == 0, err
    assert any("split loop 2 " in prompt for prompt in asked), asked
    assert not any("split loop 1 " in prompt for prompt in asked), asked
    assert _cell_errors(tmp_path / "again" / "arms.v1.json") == []


def test_a_lost_call_of_an_agentic_arm_is_counted(tmp_path, monkeypatch, capsys):
    skill = tmp_path / "loops"
    skill.mkdir()
    (skill / "SKILL.md").write_text("---\nname: loops\ndescription: split loops\n---\nUse parallel_for.\n",
                                    encoding="utf-8")
    argv = commands.arms_run(tmp_path)
    argv[argv.index("--arm") + 1] = f"baseline,skill-agent:{skill}"

    code, _out, err = drive(monkeypatch, capsys, argv,
                            lost=lambda request: bool(request.tools) and "split loop 1 " in llm.prompt_text(request))

    assert code == 1 and _line(err).startswith("1 of 6 model call(s) failed"), err
    (error,) = _cell_errors(tmp_path / "run" / "arms.v1.json")
    assert error.startswith("agent_failed: "), error


#: Of the two ``eval`` commands: the file each saves, what its line counts, how many of those one run has and the
#: model calls they make (a judged check asks the judge twice).
EVAL = {"eval questions generate": ("generated.json", "model call(s)", 4, 4),
        "eval score reference": ("reference.json", "judge check(s)", 3, 6)}


def _one_of_eval(name: str):
    return asks("Persona: Ada", "Topic: parallel_for") if name == "eval questions generate" else _first(every_call)


@pytest.mark.parametrize("name", EVAL)
def test_one_lost_call_of_an_eval_command_exits_1_after_its_file_is_saved(name, tmp_path, monkeypatch, capsys):
    code, out, err = drive(monkeypatch, capsys, commands.COMMANDS[name](tmp_path), lost=_one_of_eval(name))

    path, what, calls, _asked = EVAL[name]
    assert code == 1, err
    assert _line(err) == f"1 of {calls} {what} failed; the result is in {tmp_path / path}, so this exits 1"
    assert str(tmp_path / path) in out  # its "saved" line came first
    saved = _read(tmp_path / path)
    if name == "eval questions generate":
        assert len(saved["questions"]) == calls - 1, saved
    else:
        assert saved["run_metadata"]["summary"]["without_docs"]["errors"] == 1, saved["run_metadata"]


@pytest.mark.parametrize("name", EVAL)
def test_every_call_of_an_eval_command_lost_exits_1(name, tmp_path, monkeypatch, capsys):
    code, _out, err = drive(monkeypatch, capsys, commands.COMMANDS[name](tmp_path), lost=every_call)

    path, what, calls, _asked = EVAL[name]
    assert code == 1 and _line(err).startswith(f"all {calls} {what} failed"), err
    assert (tmp_path / path).is_file()


@pytest.mark.parametrize("name", EVAL)
def test_an_eval_command_that_lost_no_call_exits_0_with_no_line(name, tmp_path, monkeypatch, capsys):
    seen: list[str] = []

    def once(request: llm.Request) -> bool:  # a rate limit the retry absorbs
        first = not seen
        seen.append(llm.prompt_text(request))
        if first:
            raise type("RateLimitError", (Exception,), {})("429")
        return False

    code, _out, err = drive(monkeypatch, capsys, commands.COMMANDS[name](tmp_path), lost=once)

    assert code == 0 and "failed; the result is in" not in err and len(seen) == EVAL[name][3] + 1, err


@pytest.mark.parametrize("name", EVAL)
def test_the_file_of_an_eval_command_is_that_of_a_run_that_did_not_exit(name, tmp_path, monkeypatch, capsys):
    def saved_by(root: Path) -> tuple[int, str]:
        root.mkdir()
        commands.isolate(monkeypatch, root)
        random.seed(0)  # the generator samples the order of the topics
        code = drive(monkeypatch, capsys, commands.COMMANDS[name](root), lost=_one_of_eval(name))[0]
        return code, _VOLATILE.sub("", (root / EVAL[name][0]).read_text(encoding="utf-8")).replace(str(root), "")

    code, saved = saved_by(tmp_path / "a")
    monkeypatch.setattr(lost_calls, "exit_if_lost", lambda *args: None)
    monkeypatch.setattr("dokimi.commands.questions.exit_if_lost", lambda *args: None)  # it binds the name itself

    assert code == 1 and saved_by(tmp_path / "b") == (0, saved)


def test_an_arm_with_no_answer_cell_is_no_judge_call():
    scored = {"aggregate": 5, "judge_context_source": "none"}

    assert judge_calls([{"scores": {"a": None, "b": scored, "c": {"error": "empty_reply"}}}]) == Calls(0, 1)


def test_score_reference_counts_only_the_judged_checks_that_made_a_call(tmp_path, monkeypatch, capsys):
    argv = commands.score_reference(tmp_path)
    questions = _read(tmp_path / "graded.json")
    exact, judge = {"type": "exact", "value": "parallel_for"}, {"type": "judge", "criterion": "names parallel_for"}
    questions["questions"][0]["grading"]["checks"] = [exact, judge]
    second = {"type": "judge", "criterion": "names a loop"}  # skipped once the first judge check failed
    questions["questions"][1]["grading"]["checks"] = [judge, second]
    del questions["questions"][2]
    (tmp_path / "graded.json").write_text(json.dumps(questions), encoding="utf-8")

    code, _out, err = drive(monkeypatch, capsys, argv, lost=asks("split loop 2 "))

    assert code == 1 and _line(err).startswith("1 of 2 judge check(s) failed"), err


@pytest.mark.parametrize("fetched", [True, False])
def test_the_hybrid_generation_counts_its_persona_and_chunk_calls(fetched, monkeypatch):
    from dokimi.questions.llm_gen import QuestionGenerator

    page = "\n\n".join(f"Section {i}. " + "Split the loop over threads. " * 60 for i in range(6))

    def fetch(_url: str) -> str:
        if not fetched:
            raise OSError("unreachable")
        return page

    monkeypatch.setattr("dokimi.questions.chunk_gen._fetch_url", fetch)
    chunks: list[llm.Request] = []

    def model(request: llm.Request) -> llm.Reply:
        if "- Persona: " not in llm.prompt_text(request):
            chunks.append(request)
            if len(chunks) == 1:
                raise RuntimeError("boom")
        usage = UsageRecord(prompt_tokens=10, completion_tokens=5, total_tokens=15, cost_usd=0.0,
                            model=request.model, provider=request.provider)
        return llm.Reply(text='["a?", "b?"]', usage=usage, finish_reason="stop")

    generator = QuestionGenerator(model="m", provider="openai")
    persona = {"id": "p1", "name": "Ada", "description": "d", "skill_level": "advanced", "concerns": ["speed"]}
    with llm.use_adapter(model):
        generator.generate_hybrid("lib", [persona], ["parallel_for"], "http://x", total_questions=8)

    lost = 1 if fetched else 0
    assert (generator.failed_calls, generator.kept_calls) == (lost, 1 + len(chunks) - lost)
    assert len(chunks) > 1 if fetched else not chunks


def test_a_reply_that_cannot_be_recorded_is_counted_once(monkeypatch):
    from dokimi.questions.llm_gen import QuestionGenerator

    monkeypatch.setattr(QuestionGenerator, "_call_llm", lambda self, **kwargs: ["a?"])
    generator = QuestionGenerator(model="m", provider="openai")
    persona = {"name": "Ada", "skill_level": "advanced"}  # no id: the question cannot be recorded

    assert generator.generate_questions("lib", [persona], ["parallel_for"]) == []
    assert (generator.failed_calls, generator.kept_calls) == (1, 0)


def test_score_reference_with_no_judge_loses_no_call(tmp_path, monkeypatch, capsys):
    argv = commands.score_reference(tmp_path)
    at = argv.index("--judge")
    argv[at:at + 2] = ["--no-judge"]

    code, _out, err = drive(monkeypatch, capsys, argv, lost=every_call)

    assert code == 0 and "failed; the result is in" not in err, err


def test_a_judge_reply_score_reference_cannot_read_is_a_lost_call(tmp_path, monkeypatch, capsys):
    code, _out, err = drive(monkeypatch, capsys, commands.score_reference(tmp_path), text=lambda _request: "Perhaps.")

    assert code == 1 and _line(err).startswith("all 3 judge check(s) failed"), err


def test_a_lost_validation_call_of_questions_generate_is_counted(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("dokimi.questions.QuestionValidator._deduplicate",
                        lambda self, qs, protect=None: (qs, []))

    code, _out, err = drive(monkeypatch, capsys, [*commands.questions_generate(tmp_path), "--validate"],
                            lost=_first(lambda request: "answerability" in llm.prompt_text(request)))

    assert code == 1 and _line(err).startswith("1 of 8 model call(s) failed"), err
    assert len(_read(tmp_path / "generated.json")["questions"]) == 4  # the unscored question is kept


def test_a_batch_lists_a_library_that_lost_calls_apart_from_one_that_raised(tmp_path, monkeypatch, capsys):
    argv = commands.benchmark_batch(tmp_path, ("lib", "other", "third"))
    (tmp_path / "golden" / "third_golden.json").write_text("[]", encoding="utf-8")  # this library raises

    def one_library(request: llm.Request) -> bool:
        return one_answer(request) and not lost and not lost.append(request)

    lost: list = []
    code, out, err = drive(monkeypatch, capsys, argv, lost=one_library)

    summary = out[out.index("Batch complete:"):].splitlines()
    assert code == 1
    assert summary[0] == "Batch complete: 1 succeeded, 1 lost model calls, 1 failed", summary
    assert summary[1] == "  ✅ Other" and summary[2].startswith("  ⚠ Lib: 1 of 11 model call(s) failed; see "), summary
    assert summary[3].startswith("  ❌ Third: "), summary
    assert _line(err).startswith("1 of 23 model call(s) failed"), err
    assert load_artifact("run", next((tmp_path / "runs").glob("*/run.json")))["status"] == "incomplete"


def test_a_batch_with_a_library_that_raised_and_no_lost_call_exits_1(tmp_path, monkeypatch, capsys):
    argv = commands.benchmark_batch(tmp_path, ("lib", "third"))
    (tmp_path / "golden" / "third_golden.json").write_text("[]", encoding="utf-8")  # this library raises

    code, out, err = drive(monkeypatch, capsys, argv)

    assert code == 1 and "Batch complete: 1 succeeded, 1 failed" in out, out
    assert "model call(s) failed" not in err, err
