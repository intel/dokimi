# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``expected_outcome: ask``: the ask rubric on every judge path that has one, a refusal on the rest.

A question the assistant should ask back is graded by its own rubric, stamped with its own
prompt hash, and the answer rubric's hash does not change. Each path that cannot grade a
clarifying question refuses such a record before any judge call.
"""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from dokimi.artifacts import ArtifactValidationError, validate_artifact
from dokimi.eval.ask_outcome import (
    ASK, ANSWER, ASK_JUDGE_PROMPT, ASK_JUDGE_PROMPT_SHA256, AskOutcomeError, outcome_fields, outcome_of,
    render_ask_prompt, require_judgeable_outcome,
)
from dokimi.eval.arm_record import question_record
from dokimi.eval import arm_runner as arm_runner_module
from dokimi.eval.judge_context import JUDGE_CONTEXT_ARM
from dokimi.eval.arm_runner import ArmRunner
from dokimi.eval.checklist import run_checklist
from dokimi.eval.cross_judge import score_measure
from dokimi.eval.degrade import build_pairs
from dokimi.eval.judge import JUDGE_PROMPT_SHA256, Judge
from dokimi.eval.pairwise import run_arm_pairwise
from dokimi.eval.panel import JudgeConfig, JudgePanel
from dokimi.records import RecordError, record

#: The answer rubric's identity as it was before this feature. Pinned: an ask rubric must not move it.
PRE_FEATURE_JUDGE_PROMPT_SHA256 = "sha256:034292bdc6b360e52d98d0f3424e48fea41c9c8ca16a44c4b938476fc85a8499"

REPLY = "Which version of the library are you on? The fit call differs between 1.x and 2.x."
ANSWER_TEXT = "Call fit() on the estimator, then predict(). " * 8
ASK_QUESTION = "How do I set the default number of workers?"


def _ask_reply(**over):
    scores = {"clarifying_question": 95, "targets_ambiguity": 90, "avoids_guessing": 100}
    scores.update(over)
    return json.dumps({**scores, "aggregate": 0, "reasoning": {k: "ok" for k in scores}})


def _answer_reply(**over):
    scores = {"correctness": 80, "completeness": 80, "specificity": 80, "code_quality": 80,
              "actionability": 80}
    scores.update(over)
    return json.dumps({**scores, "aggregate": 0, "reasoning": {k: "ok" for k in scores}})


class _FakeLLM:
    """Returns a fixed reply and keeps every prompt it was sent."""

    def __init__(self, reply):
        self.reply = reply
        self.prompts = []

    def invoke(self, text, draw=0, cache_if=None):
        self.prompts.append(text)
        return SimpleNamespace(content=self.reply, usage=None)


def _judge(reply):
    judge = Judge.__new__(Judge)
    judge.llm = _FakeLLM(reply)
    from dokimi.spend import Spend

    judge._spend = Spend()
    judge.temperature = judge.seed = judge.unsupported_seed = None
    judge.prompt_template = None
    judge.model, judge.provider = "fake-judge", "openai"
    judge.run_metadata, judge.answers_method_version, judge.judge_placeholder = {}, 2, False
    judge.prompt_sha256 = JUDGE_PROMPT_SHA256
    judge._usage_lock, judge._redrawn_judgements = threading.Lock(), 0
    judge._resolved_models = set()
    judge._accumulate_usage = lambda usage: None
    return judge


def _answers_record(qid, text, outcome=None, **arms):
    rec = {"question_id": qid, "question_text": text,
           # A retrieved context answer: the no-retrieval placeholder is left unjudged by default.
           "with_docs": {"answer": ANSWER_TEXT, "retrieved_docs": [{"snippet": "s"}], "doc_source": "context7"},
           "without_docs": {"answer": ANSWER_TEXT}}
    if outcome is not None:
        rec["expected_outcome"] = outcome
    rec.update(arms)
    return rec


def _arms_record(qid, text, outcome=None):
    rec = {"question_id": qid, "question_text": text,
           "arms": {"baseline": {"answer": ANSWER_TEXT}, "skill": {"answer": ANSWER_TEXT + "x"}}}
    if outcome is not None:
        rec["expected_outcome"] = outcome
    return rec


# ── the vocabulary and the rubric ────────────────────────────────────────

def test_a_reply_that_asks_nothing_scores_zero_and_keeps_its_dimensions():
    judge = _judge(_ask_reply(clarifying_question=0, targets_ambiguity=0, avoids_guessing=100))
    result = judge._judge_answer("lib", ASK_QUESTION, "I cannot help with that request.", "(none)",
                                 expected_outcome=ASK)
    assert result["aggregate"] == 0
    assert result["avoids_guessing"] == 100
    assert "clarifying_question=0, gets aggregate 0" in judge.llm.prompts[0]


def test_answer_rubric_hash_is_unchanged_by_the_ask_rubric():
    assert JUDGE_PROMPT_SHA256 == PRE_FEATURE_JUDGE_PROMPT_SHA256


def test_ask_rubric_has_its_own_hash():
    assert ASK_JUDGE_PROMPT_SHA256.startswith("sha256:")
    assert ASK_JUDGE_PROMPT_SHA256 != JUDGE_PROMPT_SHA256


@pytest.mark.parametrize("record, expected", [
    ({}, ANSWER),
    ({"expected_outcome": None}, ANSWER),
    ({"expected_outcome": "answer"}, ANSWER),
    ({"expected_outcome": "ask"}, ASK),
])
def test_outcome_defaults_to_answer(record, expected):
    assert outcome_of(record) == expected


@pytest.mark.parametrize("value", ["refuse", "Ask", "", 1, ["ask"], True])
def test_unknown_outcome_is_refused_not_graded_as_an_answer(value):
    with pytest.raises(AskOutcomeError, match="expected_outcome"):
        outcome_of({"question_id": "q1", "expected_outcome": value})


def test_outcome_fields_writes_only_ask():
    assert outcome_fields({"expected_outcome": "ask"}) == {"expected_outcome": "ask"}
    assert outcome_fields({"expected_outcome": "answer"}) == {}
    assert outcome_fields({}) == {}


def test_render_keeps_a_placeholder_written_in_the_question():
    text = render_ask_prompt("write __ANSWER__ here", "reply", "ctx", "lib")
    assert "Request:** write __ANSWER__ here" in text
    assert "Reply:** reply" in text
    assert "Correctness" not in text and "Clarifying question (0-100)" in ASK_JUDGE_PROMPT


def test_schema_accepts_ask_and_absent_and_refuses_other_values():
    base = {"schema_version": "questions.v2", "questions": [{"id": "q1", "question": "How?"}]}
    validate_artifact("questions", base)
    validate_artifact("questions", {**base, "questions": [{"id": "q1", "question": "How?",
                                                            "expected_outcome": "ask"}]})
    with pytest.raises(ArtifactValidationError):
        validate_artifact("questions", {**base, "questions": [{"id": "q1", "question": "How?",
                                                                "expected_outcome": "refuse"}]})


# ── records ───────────────────────────────────────────────────────────────

def test_record_carries_the_outcome_and_defaults_to_answer():
    assert record(_answers_record("q1", "How?", "ask")).expected_outcome == "ask"
    assert record(_answers_record("q1", "How?")).expected_outcome == "answer"


def test_record_refuses_an_unknown_outcome():
    with pytest.raises(RecordError, match="expected_outcome"):
        record(_answers_record("q1", "How?", "refuse"))


# ── the answerer and the arms question record write it ───────────────────

def test_question_record_writes_ask_and_leaves_answer_records_alone():
    asked = question_record("lib", {"expected_outcome": "ask"}, "q1", "How?", None, {}, grounded_from_topics=False)
    plain = question_record("lib", {}, "q1", "How?", None, {}, grounded_from_topics=False)
    assert asked["expected_outcome"] == "ask"
    assert "expected_outcome" not in plain


def test_answerer_pair_carries_the_outcome_of_its_question():
    from dokimi.eval.answerer import Answerer

    answerer = Answerer.__new__(Answerer)
    answerer.mcp_client = None
    answerer.model, answerer.provider = "m", "openai"
    answerer._generate_without_docs = lambda question, verbatim=False: {"answer": "x", "token_usage": {}}
    pair = answerer._generate_answer_pair("lib", "lib/id", {"question": ASK_QUESTION, "id": "q1",
                                                           "expected_outcome": "ask"}, 100)
    assert pair["expected_outcome"] == "ask"
    plain = answerer._generate_answer_pair("lib", "lib/id", {"question": ASK_QUESTION, "id": "q1"}, 100)
    assert "expected_outcome" not in plain


def test_answerer_preserves_the_outcome_when_only_context_succeeded():
    from dokimi.eval.answerer import Answerer

    answerer = Answerer.__new__(Answerer)
    answerer.mcp_client = object()
    answerer._retrieve_docs = MagicMock(return_value=([{"snippet": "s"}], {}))
    answerer._generate_with_docs = MagicMock(return_value={"answer": REPLY})
    answerer._generate_without_docs = MagicMock(side_effect=RuntimeError("baseline unavailable"))
    [pair] = answerer.generate_answers("lib", "lib/id", [{"question": ASK_QUESTION, "id": "k1",
                                                         "expected_outcome": "ask"}])
    assert pair["expected_outcome"] == "ask"
    assert pair["with_docs"]["answer"] == REPLY
    assert pair["without_docs"] is None
    assert pair["error"] == "baseline unavailable"


# ── Judge: the rubric is routed on the record's outcome ──────────────────

def test_judge_asks_the_ask_rubric_and_stamps_its_hash():
    judge = _judge(_ask_reply())
    judge.prompt_template = "Custom answer rubric"
    result = judge._judge_answer("lib", ASK_QUESTION, REPLY, "(none)", expected_outcome=ASK)
    assert "Custom answer rubric" not in judge.llm.prompts[0]
    assert "Clarifying question (0-100)" in judge.llm.prompts[0]
    assert "Correctness (0-100)" not in judge.llm.prompts[0]
    assert result["expected_outcome"] == ASK
    assert result["judge_prompt_sha256"] == ASK_JUDGE_PROMPT_SHA256
    assert result["aggregate"] == round((95 + 2 * 90 + 2 * 100) / 5, 1)


def test_judge_answer_mode_is_unchanged_and_unstamped():
    judge = _judge(_answer_reply())
    result = judge._judge_answer("lib", ASK_QUESTION, ANSWER_TEXT, "(none)")
    assert "Correctness (0-100)" in judge.llm.prompts[0]
    assert "expected_outcome" not in result and "judge_prompt_sha256" not in result


def test_judge_ask_reply_missing_a_dimension_is_redrawn_not_scored():
    judge = _judge(_answer_reply())  # an answer-rubric reply to an ask question: no ask dimensions
    with pytest.raises(ValueError, match="Missing keys"):
        judge._judge_answer("lib", ASK_QUESTION, REPLY, "(none)", expected_outcome=ASK)


class _RoutingLLM(_FakeLLM):
    """Replies in the shape of whichever rubric the prompt asks for."""

    def invoke(self, text, draw=0, cache_if=None):
        self.reply = _ask_reply() if "Clarifying question (0-100)" in text else _answer_reply()
        return super().invoke(text, draw, cache_if)


def test_evaluate_answers_routes_each_record_and_stores_its_outcome(capsys):
    judge = _judge(_ask_reply())
    judge.llm = _RoutingLLM(None)
    rows = judge.evaluate_answers("lib", [_answers_record("q1", ASK_QUESTION, "ask"),
                                          _answers_record("q2", "How do I fit?")])
    by_id = {r["question_id"]: r for r in rows}
    assert by_id["q1"]["expected_outcome"] == "ask"
    assert by_id["q1"]["with_docs"]["expected_outcome"] == "ask"
    assert by_id["q1"]["with_docs"]["judge_prompt_sha256"] == ASK_JUDGE_PROMPT_SHA256
    assert by_id["q2"]["expected_outcome"] == "answer"
    assert "judge_prompt_sha256" not in by_id["q2"]["with_docs"]
    assert "Ask questions left out (graded by the ask rubric): 1" in capsys.readouterr().out
    judge.evaluate_answers("lib", [_answers_record("q2", "How do I fit?")])
    assert "Ask questions left out" not in capsys.readouterr().out


def test_failed_ask_pair_is_saved_and_the_next_answer_is_judged(tmp_path, monkeypatch):
    judge = _judge(_ask_reply())
    judge.llm = _RoutingLLM(None)
    evaluate_pair = judge._evaluate_answer_pair

    def fail_ask(library, row):
        if row.expected_outcome == ASK:
            raise RuntimeError("ask judge down")
        return evaluate_pair(library, row)

    monkeypatch.setattr(judge, "_evaluate_answer_pair", fail_ask)
    path = tmp_path / "eval.json"
    judge.evaluate_answers("lib", [_answers_record("q1", ASK_QUESTION, ASK), _answers_record("q2", "How?")],
                           output_path=path)
    ask, answer = json.loads(path.read_text())["evaluations"]
    assert (ask["expected_outcome"], ask["error"]) == (ASK, "ask judge down")
    assert answer["question_id"] == "q2" and answer["with_docs"]["aggregate"] is not None


def test_score_answer_takes_the_outcome():
    judge = _judge(_ask_reply())
    out = judge.score_answer(library_name="lib", question=ASK_QUESTION, answer=REPLY, expected_outcome=ASK)
    assert out["expected_outcome"] == ASK


# ── JudgePanel: the ask rubric on every role ─────────────────────────────

def _panel(monkeypatch, reply):
    import dokimi.eval.panel as panel_mod

    prompts = []

    def fake_llm_call(text, **kwargs):
        prompts.append(text)
        return reply

    monkeypatch.setattr(panel_mod, "llm_call", fake_llm_call)
    panel = JudgePanel(judges=[JudgeConfig(role="technical_expert", model="m", provider="openai")])
    return panel, prompts


def test_panel_scores_an_ask_with_the_ask_rubric(monkeypatch):
    panel, prompts = _panel(monkeypatch, _ask_reply())
    out = panel.score_answer(library_name="lib", question=ASK_QUESTION, answer=REPLY, expected_outcome=ASK)
    assert "Clarifying question (0-100)" in prompts[0]
    assert out["expected_outcome"] == ASK
    assert out["judge_prompt_sha256"] == ASK_JUDGE_PROMPT_SHA256
    assert out["targets_ambiguity"] == 90.0
    assert out["aggregate"] == round((95 + 2 * 90 + 2 * 100) / 5, 1)


def test_panel_answer_mode_is_unchanged(monkeypatch):
    panel, prompts = _panel(monkeypatch, _answer_reply())
    out = panel.score_answer(library_name="lib", question="How?", answer=ANSWER_TEXT)
    assert '"correctness"' in prompts[0] and "Clarifying question" not in prompts[0]
    assert "expected_outcome" not in out and "judge_prompt_sha256" not in out


def test_panel_evaluate_answers_stamps_the_verdict_rows(monkeypatch):
    panel, _ = _panel(monkeypatch, _ask_reply())
    rows = panel.evaluate_answers([_answers_record("q1", ASK_QUESTION, "ask")], "lib")
    assert rows[0]["expected_outcome"] == "ask"
    assert rows[0]["with_docs"]["judge_prompt_sha256"] == ASK_JUDGE_PROMPT_SHA256
    assert rows[0]["with_docs"]["dimensions"]["targets_ambiguity"] == 90.0


# ── ArmRunner.judge ───────────────────────────────────────────────────────

def test_arm_runner_routes_an_ask_record_and_stores_its_outcome():
    runner = ArmRunner.__new__(ArmRunner)
    runner.judge_context = MagicMock()
    runner.judge_context.resolve_with_source.return_value = ("ctx", "none")
    runner.judge_context.digest_of.return_value = None
    judge = MagicMock()
    judge.score_answer.return_value = {"aggregate": 90.0, "expected_outcome": "ask"}
    rows = runner.judge(judge, "lib", [_arms_record("q1", ASK_QUESTION, "ask"),
                                       _arms_record("q2", "How do I fit?")])
    by_id = {r["question_id"]: r for r in rows}
    assert by_id["q1"]["expected_outcome"] == "ask"
    assert by_id["q2"]["expected_outcome"] == "answer"
    kwargs_by_question = {c.kwargs["question"]: c.kwargs for c in judge.score_answer.call_args_list}
    assert kwargs_by_question[ASK_QUESTION]["expected_outcome"] == ASK
    assert "expected_outcome" not in kwargs_by_question["How do I fit?"]


# ── paths with no ask rubric refuse before any judge call ────────────────

def test_pairwise_refuses_an_ask_record_before_judging():
    judge = MagicMock()
    with pytest.raises(AskOutcomeError, match="'q1'"):
        run_arm_pairwise([_arms_record("q1", ASK_QUESTION, "ask")], judge)
    judge.compare.assert_not_called()


def test_checklist_refuses_an_ask_record_before_judging():
    ask = MagicMock()
    with pytest.raises(AskOutcomeError, match="'q1'"):
        run_checklist([_arms_record("q1", ASK_QUESTION, "ask")], {"q1": ["fit"]}, ask)
    ask.assert_not_called()


def test_checklist_refuses_a_question_set_ask_on_an_unstamped_record():
    ask = MagicMock()
    with pytest.raises(AskOutcomeError, match="'q1'"):
        run_checklist([_arms_record("q1", ASK_QUESTION)], {"q1": ["fit"]}, ask, asks={"q1"})
    ask.assert_not_called()


def test_checklist_cli_refuses_a_question_set_ask_before_any_judge_call(tmp_path, monkeypatch, capsys):
    from dokimi import cli
    import dokimi.commands.judge_reliability as judge_reliability
    import dokimi.eval.judge as judge_module

    answers, questions, out = tmp_path / "arms.json", tmp_path / "questions.json", tmp_path / "out.json"
    answers.write_text(json.dumps({"answers": [_arms_record("q1", ASK_QUESTION)]}), encoding="utf-8")
    questions.write_text(json.dumps({"questions": [{"id": "q1", "question": ASK_QUESTION, "expected_outcome": "ask",
                                                    "expected_topics": ["asks which version"]}]}), encoding="utf-8")
    judge, probe = MagicMock(), MagicMock()
    monkeypatch.setattr(judge_module, "Judge", judge)
    monkeypatch.setattr(judge_reliability, "_check_judge_temperature", probe)
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "score", "checklist", "--answers", str(answers),
                                     "--questions", str(questions), "--out", str(out)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    assert "'q1' expects an ask" in capsys.readouterr().err
    probe.assert_not_called()
    judge.assert_not_called()
    assert not out.exists()


def test_score_measure_only_scores_answer_questions():
    scorer = MagicMock(return_value=50.0)
    measure = score_measure([_arms_record("k1", ASK_QUESTION, "ask"),
                             _arms_record("q1", "How do I fit?")], scorer, name="j", library="lib")
    assert measure.scores == {("q1", "baseline"): 50.0, ("q1", "skill"): 50.0}
    assert scorer.call_count == 2
    assert all(call.args[1] == "How do I fit?" for call in scorer.call_args_list)


def test_refusal_names_the_original_index_for_anonymous_ask():
    row = {"id": "legacy", "without_docs": {"answer": REPLY}, "expected_outcome": "ask"}
    with pytest.raises(AskOutcomeError, match="record #1"):
        require_judgeable_outcome([row], "checklist", start=1)


def test_degradation_pairs_refuse_an_ask_record_before_judging():
    answers = [_arms_record(f"q{i}", f"question {i}?") for i in range(4)]
    answers.append(_arms_record("q9", ASK_QUESTION, "ask"))
    with pytest.raises(AskOutcomeError, match="'q9'"):
        build_pairs(answers, n_bases=5, min_chars=10)


def test_ragas_refuses_an_ask_record_before_any_call(monkeypatch):
    import dokimi.eval.ragas_eval as ragas_mod

    ragas_evaluate = MagicMock()
    monkeypatch.setattr(ragas_mod, "_import_ragas_runtime", lambda: (MagicMock(), ragas_evaluate))
    ev = ragas_mod.RagasEvaluator.__new__(ragas_mod.RagasEvaluator)
    ev._requested = {"faithfulness", "answer_relevancy"}
    ev._metric_objects, ev._ragas_llm = [], MagicMock()
    rec = {"question_id": "q2", "question_text": ASK_QUESTION, "expected_outcome": "ask",
           "with_docs": {"answer": "a", "retrieved_docs": [{"snippet": "s"}]}, "without_docs": {"answer": "b"}}
    with pytest.raises(AskOutcomeError, match="'q2'"):
        ev.evaluate([rec])
    ragas_evaluate.assert_not_called()


def test_refusal_skips_a_record_with_nothing_to_judge():
    unanswered = {"question_id": "q2", "expected_outcome": "ask", "error": "timeout",
                  "with_docs": None, "without_docs": None}
    assert require_judgeable_outcome([unanswered], "pairwise") is None


def test_refusal_advises_only_commands_that_exist():
    from dokimi.cli_routes import LEAVES

    with pytest.raises(AskOutcomeError) as exc:
        require_judgeable_outcome([_answers_record("q1", "x", "ask")], "pairwise")
    advice = str(exc.value).rsplit("(", 1)[1].rstrip(")")
    named = [tuple(w for w in item.split() if not w.startswith("--")) for item in advice.split(",")]
    assert named and all(path in {leaf.path for leaf in LEAVES} for path in named), named


def test_refusal_names_the_path():
    with pytest.raises(AskOutcomeError, match="pairwise"):
        require_judgeable_outcome([_answers_record("q1", "x", "ask")], "pairwise")


def test_reference_scoring_refuses_an_ask_record_before_judging():
    from dokimi.eval.reference_run import score

    ask = MagicMock(return_value="yes")
    data = {"answers": [{"question_id": "q1", "question_text": ASK_QUESTION, "expected_outcome": "ask",
                         "without_docs": {"answer": "Sure: set workers to 4 in the config file."}}]}
    questions = [{"id": "q1", "question": ASK_QUESTION, "grading": {"checks": [
        {"type": "judge", "criterion": "The reply asks which version or platform the user means"}]}}]
    with pytest.raises(AskOutcomeError, match="'q1'"):
        score(data, questions, ask=ask)
    ask.assert_not_called()


def test_reference_scoring_refuses_a_question_set_ask_on_an_unstamped_answer():
    from dokimi.eval.reference_run import score

    ask = MagicMock(return_value="yes")
    data = {"answers": [{"question_id": "q1", "question_text": ASK_QUESTION,
                         "without_docs": {"answer": "Sure: set workers to 4 in the config file."}}]}
    questions = [{"id": "q1", "question": ASK_QUESTION, "expected_outcome": "ask", "grading": {"checks": [
        {"type": "judge", "criterion": "The reply asks which version or platform the user means"}]}}]
    with pytest.raises(AskOutcomeError, match="'q1'"):
        score(data, questions, ask=ask)
    ask.assert_not_called()


# ── headline stats exclude ask cells; ask cells get their own block ──────

def _judged_row(qid, outcome, baseline, skill):
    return {"question_id": qid, "question_text": "q", "expected_outcome": outcome,
            "scores": {"baseline": {"aggregate": baseline}, "skill": {"aggregate": skill}},
            "deltas_vs_baseline": {}}


def _summarizing_runner():
    runner = ArmRunner.__new__(ArmRunner)
    runner.treatments = [SimpleNamespace(name="baseline"), SimpleNamespace(name="skill")]
    runner.turn_reminder = None
    runner.stats_correction = "holm"
    return runner


def test_headline_means_and_deltas_are_the_answer_rows_alone():
    answers = [_judged_row("a1", "answer", 80, 60), _judged_row("a2", "answer", 70, 50)]
    asks = [_judged_row("k1", "ask", 10, 90)]
    mixed = _summarizing_runner()._summarize(answers + asks, "baseline")
    alone = _summarizing_runner()._summarize(answers, "baseline")
    assert mixed["per_arm"] == alone["per_arm"]
    assert mixed["per_arm"]["baseline"] == {"avg_aggregate": 75.0, "n": 2, "errors": 0,
                                            "delta_vs_baseline": None}


def test_ask_cells_get_their_own_block_with_count_and_mean():
    rows = [_judged_row("a1", "answer", 80, 60), _judged_row("k1", "ask", 10, 90),
            _judged_row("k2", "ask", 30, 70)]
    summary = _summarizing_runner()._summarize(rows, "baseline")
    assert summary["ask"] == {"cells": 2, "per_arm": {
        "baseline": {"avg_aggregate": 20.0, "n": 2, "errors": 0},
        "skill": {"avg_aggregate": 80.0, "n": 2, "errors": 0},
    }}


def test_no_ask_cells_leaves_the_summary_without_an_ask_block():
    summary = _summarizing_runner()._summarize([_judged_row("a1", "answer", 80, 60)], "baseline")
    assert "ask" not in summary


def test_run_stamps_the_ask_rubric_hash_only_when_ask_cells_are_present(monkeypatch):
    judge = SimpleNamespace(prompt_sha256=JUDGE_PROMPT_SHA256, model="m", provider="p", temperature=0)
    runner = _summarizing_runner()
    runner.model, runner.provider, runner.harness = "m", "p", "h"
    runner.plugin_set = {"plugin_set": "none", "plugin_set_id": "x", "plugins": []}
    runner.grounded_from_topics, runner.session_turns = False, None
    runner.judge_context = SimpleNamespace(mode=JUDGE_CONTEXT_ARM)
    runner.matrix_cell = None
    for name in ("_run_config", "_cost_summary", "_summarize_agentic_usage"):
        monkeypatch.setattr(runner, name, lambda *a, **k: {})
    monkeypatch.setattr(arm_runner_module, "cite_judge_materials", lambda *a: {})
    answers_only = runner.build_output("lib", [], [_judged_row("a1", "answer", 80, 60)],
                                       judge=judge)
    assert "ask_judge_prompt_sha256" not in answers_only
    assert answers_only["judge_prompt_sha256"] == JUDGE_PROMPT_SHA256
    with_ask = runner.build_output("lib", [], [_judged_row("k1", "ask", 10, 90)], judge=judge)
    assert with_ask["ask_judge_prompt_sha256"] == ASK_JUDGE_PROMPT_SHA256
    assert with_ask["judge_prompt_sha256"] == JUDGE_PROMPT_SHA256


def test_ragas_cli_refuses_ask_answers_before_grading(monkeypatch, capsys, tmp_path):
    from dokimi.cli import main
    from dokimi.commands import evaluate
    from dokimi.eval import ragas_eval

    monkeypatch.setattr(evaluate, "_require_ragas", lambda: None)
    evaluate_ragas = MagicMock()
    monkeypatch.setattr(ragas_eval, "_import_ragas_runtime", lambda: (MagicMock(), evaluate_ragas))

    def without_client(self, **kwargs):
        self._requested = {"faithfulness", "answer_relevancy"}
        self._metric_objects, self._ragas_llm = [], MagicMock()

    monkeypatch.setattr(ragas_eval.RagasEvaluator, "__init__", without_client)
    path = tmp_path / "mixed.json"
    ask = _answers_record("k1", ASK_QUESTION, "ask")
    ask["with_docs"]["retrieved_docs"] = [{"snippet": "Reference"}]
    path.write_text(json.dumps({"answers": [_answers_record("q1", "How?"), ask]}), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "score", "ragas", "--answers", str(path)])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    assert "question 'k1' expects an ask" in capsys.readouterr().err
    assert not path.with_name("mixed_ragas.json").exists()
    evaluate_ragas.assert_not_called()


def test_join_takes_the_evaluations_ask_when_the_answers_record_has_no_outcome():
    """`join` falls back to the evaluation's metadata where the answers record has none."""
    from dokimi.records import join

    evaluated = {"question_id": "q1", "expected_outcome": "ask", "scores": {"baseline": {"aggregate": 90}}}
    assert join([{"question_id": "q1"}], [evaluated])[0].expected_outcome == "ask"
    stamped = {"question_id": "q1", "expected_outcome": "answer"}
    assert join([stamped], [evaluated])[0].expected_outcome == "answer"


def test_a_null_answers_outcome_joined_to_an_ask_evaluation_is_refused_before_judging():
    """A null outcome reads as unstamped (questions.v2): the joined raw record keeps the evaluation's ask."""
    from dokimi.records import join

    answers = {**_arms_record("q1", ASK_QUESTION), "expected_outcome": None}
    evaluated = {"question_id": "q1", "expected_outcome": "ask", "scores": {"baseline": {"aggregate": 90}}}
    joined = join([answers], [evaluated])
    assert joined[0].raw["expected_outcome"] == "ask"
    judge, ask = MagicMock(), MagicMock()
    with pytest.raises(AskOutcomeError, match="'q1'"):
        run_arm_pairwise(joined, judge)
    judge.compare.assert_not_called()
    with pytest.raises(AskOutcomeError, match="'q1'"):
        run_checklist(joined, {"q1": ["fit"]}, ask)
    ask.assert_not_called()
