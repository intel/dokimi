# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``evaluate`` and ``benchmark`` answer and judge through ``ArmRunner`` (#228 step 4c).

What the parity table (``test_answering_stack_parity.py``) cannot see: the checkpoint the run keeps
while it answers (#1004) and drops once its answers file is saved, what ``--debug-retrieval`` and the
question set add to the files, and that the files are what the arms adapter makes of the run.
"""

from __future__ import annotations

import json

import pytest

from dokimi.artifacts import ENVELOPE_KEYS
from dokimi.commands.arms import _Partial, pipeline_checkpoint
from dokimi.eval import arm_runner as arm_runner_mod
from dokimi.eval.arms_adapter import to_binary
from dokimi.orchestrator import arm_answering as arm_answering_mod
from dokimi.orchestrator import pipeline as pipeline_mod
from dokimi.orchestrator.pipeline_settings import EvaluationSettings
from dokimi.records import load
from tests.answering_stack_parity import (
    JUDGE_MODEL, JUDGE_PROVIDER, PRODUCT, QUESTIONS, run_stack_a, run_stack_p,
)

USAGE = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}
TWO = [{"id": "q1", "question": "How do I parallelize a loop?"},
       {"id": "q2", "question": "How do I sum an array in parallel?"}]


class _Docs:
    """A doc source with one document for every question."""

    def resolve_library_id(self, product):
        return "lib/id"

    def get_library_docs(self, library_id, query, **kwargs):
        return [{"source": "docs/a.md", "content": f"About {query}: use parallel_for."}]


def _sources(monkeypatch) -> None:
    """The doc source above, and the lexical reranker."""
    from dokimi.eval import reranker as reranker_mod

    monkeypatch.setattr(reranker_mod, "SENTENCE_TRANSFORMERS_AVAILABLE", False)
    monkeypatch.setattr(pipeline_mod, "create_doc_source_client", lambda source: _Docs())


def _pipeline(monkeypatch, tmp_path, **kwargs):
    _sources(monkeypatch)
    return pipeline_mod.EvaluationPipeline(settings=EvaluationSettings(product="lib", output_dir=tmp_path, description="d", model="m",
                                           provider="openai", **kwargs))


def _answers_until(monkeypatch, crash_on_call: int) -> list:
    """Every answer call returns an answer, until call *crash_on_call*, which is interrupted (Ctrl-C)."""
    calls = []

    def call(**kwargs):
        calls.append(kwargs)
        if len(calls) == crash_on_call:
            raise KeyboardInterrupt
        return f"answer {len(calls)}", USAGE

    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", call)
    return calls


def test_a_run_interrupted_while_answering_keeps_its_answered_questions(monkeypatch, tmp_path, capsys):
    _answers_until(monkeypatch, crash_on_call=3)  # q1's two arms, then q2's first
    pipe = _pipeline(monkeypatch, tmp_path, checkpoint=pipeline_checkpoint)

    with pytest.raises(KeyboardInterrupt):
        pipe._generate_answers(TWO, concurrency=1)

    partial = tmp_path / "answers" / "lib.partial.json"
    assert not pipe.answers_path.exists()
    assert f"The run failed before its answers file was saved (1 answered questions are kept in {partial})" \
        in capsys.readouterr().err
    kept = json.loads(partial.read_text(encoding="utf-8"))
    assert (kept["schema_version"], kept["method_version"], kept["partial"]) == (
        "arms.v1", 4, {"questions_requested": 2, "questions_recorded": 1})
    # It reads as an answers file through the adapter: q1, both conditions, and a stop block.
    answers, evaluation = to_binary(kept)
    assert evaluation is None
    assert [(a["question_id"], a["with_docs"]["answer"], a["without_docs"]["answer"]) for a in answers["answers"]] \
        == [("q1", "answer 2", "answer 1")]
    assert answers["terminated"] == {"questions_requested": 2, "questions_recorded": 1}


def test_a_failed_answers_save_names_the_checkpoint_that_keeps_the_answers(monkeypatch, tmp_path, capsys):
    """Every answer is paid for, and the answers file cannot be written: the partial file is where they are."""
    import dokimi.artifacts

    real = dokimi.artifacts.save_artifact

    def save(kind, payload, path, *args, **kwargs):
        if kind == "answers":
            raise OSError(28, "No space left on device")
        return real(kind, payload, path, *args, **kwargs)

    _answers_until(monkeypatch, crash_on_call=0)
    monkeypatch.setattr(arm_answering_mod, "save_artifact", save)
    pipe = _pipeline(monkeypatch, tmp_path, checkpoint=pipeline_checkpoint)

    with pytest.raises(OSError, match="No space left on device"):
        pipe._generate_answers(TWO, concurrency=1)

    partial = tmp_path / "answers" / "lib.partial.json"
    assert f"The run failed before its answers file was saved (2 answered questions are kept in {partial})" \
        in capsys.readouterr().err
    assert json.loads(partial.read_text(encoding="utf-8"))["partial"]["questions_recorded"] == 2


def test_a_run_that_saves_its_answers_file_drops_its_checkpoint(monkeypatch, tmp_path):
    saved = []

    class Spy(_Partial):
        def save(self, output):
            saved.append(output["partial"]["questions_recorded"])
            super().save(output)

    _answers_until(monkeypatch, crash_on_call=0)
    pipe = _pipeline(monkeypatch, tmp_path, checkpoint=Spy)

    pipe._generate_answers(TWO, concurrency=1)

    assert saved == [1, 2]  # after each question
    assert sorted(p.name for p in (tmp_path / "answers").iterdir()) == ["lib.json"]
    assert [r.question_id for r in load(pipe.answers_path)] == ["q1", "q2"]


def test_evaluate_keeps_the_answered_questions_of_a_crashed_run(monkeypatch, tmp_path, capsys):
    """The command hands the pipeline its checkpoint: an interrupted `evaluate` leaves the partial file."""
    from dokimi.cli import build_parser
    from dokimi.orchestrator import EvaluationPipeline

    _answers_until(monkeypatch, crash_on_call=3)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    _sources(monkeypatch)
    monkeypatch.setattr(EvaluationPipeline, "run", lambda self, **kw: self._generate_answers(TWO, concurrency=1))
    args = build_parser().parse_args(["evaluate", "--product", "lib", "--description", "d",
                                      "--out-dir", str(tmp_path)])

    with pytest.raises(KeyboardInterrupt):
        args.func(args)

    kept = json.loads((tmp_path / "answers" / "lib.partial.json").read_text(encoding="utf-8"))
    assert kept["partial"] == {"questions_requested": 2, "questions_recorded": 1}


def test_a_batch_goes_on_past_a_library_whose_checkpoint_cannot_be_written(monkeypatch, tmp_path, capsys):
    """A failed checkpoint save fails its library, as an unwritable answers file did: the next one still runs."""
    from dokimi.cli import build_parser
    from dokimi.orchestrator import EvaluationPipeline

    _answers_until(monkeypatch, crash_on_call=0)
    _sources(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(EvaluationPipeline, "run", lambda self, **kw: self._generate_answers(TWO, concurrency=1))
    registry = tmp_path / "products.yaml"
    registry.write_text("products:\n  first:\n    name: First\n    description: d\n"
                        "  second:\n    name: Second\n    description: d\n", encoding="utf-8")
    locked = tmp_path / "out" / "first_final" / "answers"
    locked.mkdir(parents=True)
    locked.chmod(0o555)
    args = build_parser().parse_args(["benchmark", "batch", "--libraries", "first,second", "--registry",
                                      str(registry), "--out-dir", str(tmp_path / "out")])
    try:
        with pytest.raises(SystemExit) as exit_:
            args.func(args)
    finally:
        locked.chmod(0o755)

    assert exit_.value.code == 1
    err = capsys.readouterr().err
    assert f"FAILED: first — cannot write {locked / 'first.partial.json'}" in err
    assert (tmp_path / "out" / "second_final" / "answers" / "second.json").is_file()


def test_an_unnameable_checkpoint_is_refused_before_any_answer(monkeypatch, tmp_path):
    calls = _answers_until(monkeypatch, crash_on_call=0)

    class Unnameable(_Partial):
        def name(self):
            raise pipeline_mod.InputError("cannot write the checkpoint")

    with pytest.raises(pipeline_mod.InputError, match="cannot write the checkpoint"):
        _pipeline(monkeypatch, tmp_path, checkpoint=Unnameable)
    assert calls == []


@pytest.mark.parametrize("kept, fallback", [(True, False), (False, True)], ids=["kept", "none-passed-rerank"])
def test_debug_retrieval_records_the_docs_arms_retrieval_counts(monkeypatch, tmp_path, kept, fallback):
    from dokimi.eval import reranker as reranker_mod

    class Reranker:
        def __init__(self, threshold):
            pass

        def rerank(self, question, docs):
            return [dict(d, relevance_score=0.9) for d in docs] if kept else []

    _answers_until(monkeypatch, crash_on_call=0)
    pipe = _pipeline(monkeypatch, tmp_path, debug_retrieval=True)
    monkeypatch.setattr(reranker_mod, "SimpleReranker", Reranker)

    pipe._generate_answers(TWO[:1], concurrency=1)

    (record,) = json.loads(pipe.answers_path.read_text(encoding="utf-8"))["answers"]
    meta = record["with_docs"]["retrieval_metadata"]
    assert {k: meta[k] for k in ("arm_kind", "library_id", "raw_count", "after_rerank", "fallback_triggered")} == {
        "arm_kind": "docs", "library_id": "lib/id", "raw_count": 1, "after_rerank": int(kept),
        "fallback_triggered": fallback}
    assert "retrieval_metadata" not in record["without_docs"]


def test_without_debug_retrieval_no_retrieval_metadata_is_written(monkeypatch, tmp_path):
    _answers_until(monkeypatch, crash_on_call=0)
    pipe = _pipeline(monkeypatch, tmp_path)

    pipe._generate_answers(TWO[:1], concurrency=1)

    (record,) = json.loads(pipe.answers_path.read_text(encoding="utf-8"))["answers"]
    assert "retrieval_metadata" not in record["with_docs"]


def test_the_files_are_the_adapters_reading_of_the_arms_run(monkeypatch, tmp_path, provider_calls):
    """The pipeline's answers and eval are ``to_binary`` of the arms run that ``arms run`` would make on the same
    fixture, with the pipeline's own fields on top: the method version, and the question set and model."""
    with pytest.MonkeyPatch.context() as mp:
        p = run_stack_p(mp, tmp_path / "p", provider_calls)
    with pytest.MonkeyPatch.context() as mp:
        a = run_stack_a(mp, tmp_path / "a", provider_calls, max_tokens=None, temperature=None, seed=None)
    answers, evaluation = to_binary(a.artifact)
    assert evaluation is not None
    p_eval = json.loads((tmp_path / "p" / "eval" / f"{PRODUCT}.json").read_text(encoding="utf-8"))

    def strip(payload):  # the stamps of the save and the times, and the fields only the pipeline writes
        return {k: v for k, v in payload.items()
                if k not in ("schema_version", *ENVELOPE_KEYS, "generated_at", "evaluated_at",
                             "method_version", "retrieval", "run_metadata")}

    assert strip(p.artifact) == strip(answers)
    assert strip(p_eval) == strip(evaluation)
    assert p.artifact["retrieval"] == p_eval["retrieval"] == {"top_k": 3, "rerank_threshold": 0.3, "retrieval_tokens": 4000}
    assert p.artifact["method_version"] == p_eval["method_version"] == 4
    assert p_eval["run_metadata"] == {**evaluation["run_metadata"], "question_model": "fixture-answer-model",
                                      "question_provider": "openai", "question_set_hash": None}
    assert (p_eval["judge_model"], p_eval["judge_provider"]) == (JUDGE_MODEL, JUDGE_PROVIDER)
    assert len(p_eval["evaluations"]) == len(QUESTIONS)


def test_run_records_the_question_set_hash_in_both_files(monkeypatch, tmp_path):
    _answers_until(monkeypatch, crash_on_call=0)
    monkeypatch.setattr("dokimi.eval.Judge", _FakeJudge)
    pipe = _pipeline(monkeypatch, tmp_path)

    pipe._evaluate_answers(pipe._generate_answers(TWO, concurrency=1, question_set_hash="abc123"),
                           question_set_hash="abc123")

    answers = json.loads(pipe.answers_path.read_text(encoding="utf-8"))
    evaluation = json.loads(pipe.eval_path.read_text(encoding="utf-8"))
    assert answers["question_set_hash"] == evaluation["run_metadata"]["question_set_hash"] == "abc123"
    assert [(e["with_docs"]["aggregate"], e["without_docs"]["aggregate"], e["delta"])
            for e in evaluation["evaluations"]] == [(70.0, 50.0, 20.0)] * 2


class _FakeJudge:
    """Scores an answer given documents 70, one without 50."""

    def __init__(self, **kwargs):
        self.model, self.provider = kwargs["model"], kwargs["provider"]

    def score_answer(self, **kwargs):
        return {"aggregate": 50.0 if kwargs["context"].startswith("(No documentation") else 70.0}


def test_the_judge_step_prints_each_score_and_the_averages(monkeypatch, tmp_path, capsys):
    """As ``Judge.evaluate_answers`` did before step 4c: a line per judged answer, a failure with its reason."""
    class Flaky(_FakeJudge):
        def score_answer(self, **kwargs):
            if kwargs["question"] == TWO[1]["question"] and not kwargs["context"].startswith("(No documentation"):
                raise RuntimeError("judge down")
            return super().score_answer(**kwargs)

    _answers_until(monkeypatch, crash_on_call=0)
    monkeypatch.setattr("dokimi.eval.Judge", Flaky)
    pipe = _pipeline(monkeypatch, tmp_path)
    arms = pipe._generate_answers(TWO, concurrency=1)
    capsys.readouterr()

    pipe._evaluate_answers(arms, concurrency=1)

    out = capsys.readouterr().out.splitlines()
    assert out[0] == f"Evaluating 4 answers with judge: {pipe.judge_provider}/{pipe.judge_model} (concurrency=1)"
    assert out[1:5] == ["[1/4] q1 ✓ 50.0", "[2/4] q1 ✓ 70.0", "[3/4] q2 ✓ 50.0", "[4/4] q2 ✗ judge down"]
    assert out[-3:] == ["  Context avg:      70.0", "  Baseline avg:     50.0", "  Average delta:    20.0"]



def test_judge_progress_names_each_question_when_two_share_their_text(monkeypatch, tmp_path, capsys):
    """Each progress line names the question the runner judged, not the last one with the same text."""
    class ByTruth(_FakeJudge):
        def score_answer(self, **kwargs):
            return {"aggregate": {"A": 10.0, "B": 20.0}[kwargs["ground_truth"]]}

    twins = [{"id": "q1", "question": "How do I sum?", "ground_truth_chunk": "A"},
             {"id": "q2", "question": "How do I sum?", "ground_truth_chunk": "B"}]
    _answers_until(monkeypatch, crash_on_call=0)
    monkeypatch.setattr("dokimi.eval.Judge", ByTruth)
    pipe = _pipeline(monkeypatch, tmp_path)
    arms = pipe._generate_answers(twins, concurrency=1)
    capsys.readouterr()

    pipe._evaluate_answers(arms, concurrency=1)

    out = capsys.readouterr().out.splitlines()
    assert out[1:5] == ["[1/4] q1 ✓ 10.0", "[2/4] q1 ✓ 10.0", "[3/4] q2 ✓ 20.0", "[4/4] q2 ✓ 20.0"]


def test_an_ask_question_keeps_its_rows_and_stays_out_of_the_averages(monkeypatch, tmp_path, capsys):
    """As the answerer and the judge wrote them before step 4c: stamped, graded by the ask rubric, not averaged."""
    class Rubrics(_FakeJudge):
        def score_answer(self, **kwargs):
            if kwargs.get("expected_outcome") == "ask":
                return {"aggregate": 5.0}
            return super().score_answer(**kwargs)

    questions = [TWO[0], {"id": "k1", "question": "Which version should I use?", "expected_outcome": "ask"}]
    _answers_until(monkeypatch, crash_on_call=0)
    monkeypatch.setattr("dokimi.eval.Judge", Rubrics)
    pipe = _pipeline(monkeypatch, tmp_path, checkpoint=pipeline_checkpoint)
    arms = pipe._generate_answers(questions, concurrency=1)
    capsys.readouterr()

    pipe._evaluate_answers(arms, concurrency=1)

    answers = json.loads(pipe.answers_path.read_text(encoding="utf-8"))["answers"]
    evaluations = json.loads(pipe.eval_path.read_text(encoding="utf-8"))["evaluations"]
    assert [(a["question_id"], a.get("expected_outcome"), a["with_docs"]["answer"]) for a in answers] \
        == [("q1", None, "answer 2"), ("k1", "ask", "answer 4")]
    assert [(e["question_id"], e.get("expected_outcome"), e["with_docs"]["aggregate"], e["delta"])
            for e in evaluations] == [("q1", None, 70.0, 20.0), ("k1", "ask", 5.0, 0.0)]
    out = capsys.readouterr().out.splitlines()
    assert "  Ask questions left out (graded by the ask rubric): 1" in out
    assert out[-3:] == ["  Context avg:      70.0", "  Baseline avg:     50.0", "  Average delta:    20.0"]
