# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Characterization of the two answering stacks (#228 step 1). No behaviour is changed here.

Both stacks answer and judge the same six-question fixture. Today's values of
every difference listed in #228 are pinned in :data:`PINNED`, one row per
observation, labelled with the #228 difference it belongs to (D1-D9), or
"shared"/"only" for the parts that match or exist on one side only.

A later PR that changes one difference flips the rows for that difference, and
only the rows whose comment names it (the D9 delta moved with D3 in step 3, see
the table), so the diff of that PR shows the change in numbers. A difference that is
gone has no row left and is listed in :data:`RESOLVED`. Each row is
``(difference, key, p_value, a_value)``: P is Stack P (``EvaluationPipeline``;
it answers and judges through ``ArmRunner`` since step 4c and writes its files
through the arms adapter), A is Stack A (``ArmRunner`` as ``arms run`` drives it).
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from dokimi import llm
from tests.answering_stack_parity import (
    DOCS_QUERY,
    EMPTY_QUERY,
    GROUND_TRUTH_CHUNK,
    GROUND_TRUTH_QUERY,
    PRODUCT,
    QUESTIONS,
    RERANK_QUERY,
    REGISTRY_ID,
    Observed,
    answer_calls,
    answer_record,
    classify_answer,
    context_shape,
    distinct,
    docs_block,
    judge_context_strings,
    judge_inputs_for,
    prompt_shape,
    request_shape,
    run_stack_a,
    run_stack_p,
)

QTEXT = {q["id"]: q["question"] for q in QUESTIONS}
DIFFERENCES = {f"D{i}" for i in range(1, 10)}
# Differences no stack has any more, with the #228 step that removed them.
RESOLVED = {
    "D1": "step 3: Stack P retrieves through DocTreatment",
    "D3": "step 3: the shared retrieval keeps the raw docs when the reranker raises",
    "D2": "step 4c: the pipeline's docs arm answers a question with no docs with the plain prompt, judged",
    "D5": "step 4c: the pipeline's judge sees the arm's whole material, through ArmRunner",
}

# (difference, key, value on Stack P, value on Stack A). Pinned at main b69b15f8.
PINNED: Tuple[Tuple[str, str, Any, Any], ...] = (
    # shared: the two stacks agree today
    ("shared", "retrieval.count", 6, 6),
    ("shared", "reranker.calls", 5, 5),
    ("shared", "answer.roles", ("user",), ("user",)),
    ("shared", "answer.system", None, None),
    ("shared", "answer.cache_blocks", False, False),
    # retrieval request (D1 until step 3), A's docs arm given P's retrieval budget of 4000: one request.
    # What each side asked for, not what came back: both get 4 docs; both ask for top_k=3.
    ("shared", "retrieval.passed", ("max_results", "max_tokens"), ("max_results", "max_tokens")),
    ("shared", "retrieval.max_results", 3, 3),
    ("shared", "retrieval.max_tokens", 4000, 4000),
    # D7: the arms commands have no retrieval budget flag (step 5), so the client default 8000 applies.
    ("D7", "retrieval.max_tokens.unset_on_a", 4000, 8000),
    # no docs found (D2 until step 4c): both docs arms answer with the plain prompt
    ("shared", "empty.answer_kinds", ("plain", "plain"), ("plain", "plain")),
    ("shared", "empty.with_docs_answer", "model_reply", "model_reply"),
    # reranker raises (D3 until step 3): both answer from the raw docs
    ("shared", "rerank.answer_kinds", ("docs", "plain"), ("docs", "plain")),
    ("shared", "rerank.with_docs_answer", "model_reply", "model_reply"),
    # D4 answer call: intended. The pipeline commands have no output ceiling, temperature or seed flag
    # (their --max-tokens is the retrieval budget, step 5), so P sends none; the A fixture passes all three.
    ("D4", "answer.max_tokens", None, 4000),
    ("D4", "answer.temperature", None, 0.0),
    ("D4", "answer.seed", None, 1),
    # the prompts (D4 until step 4c): ArmRunner's on both
    (
        "shared",
        "docs_prompt.first_line",
        "You are answering a user question.",
        "You are answering a user question.",
    ),
    ("shared", "docs_prompt.order", ("context", "question"), ("context", "question")),
    ("shared", "docs_prompt.guidance", ("where_relevant",), ("where_relevant",)),
    (
        "shared",
        "plain_prompt.first_line",
        "Answer the following user question. Be specific and include code examples if relevant.",
        "Answer the following user question. Be specific and include code examples if relevant.",
    ),
    # what the judge sees (D5 until step 4c): the whole material on both
    (
        "shared",
        "judge.docs_context.q-docs",
        {"starts_with": "Passage", "chunks": 3, "whole_passage": True},
        {"starts_with": "Passage", "chunks": 3, "whole_passage": True},
    ),
    (
        "shared",
        "judge.baseline_context.q-docs",
        "(No documentation retrieved)",
        "(No documentation retrieved)",
    ),
    # D6 judge temperature (CLI: P = benchmark run, A = arms run)
    ("D6", "cli.judge_temperature_flag", True, True),
    # D7 --retrieval-tokens / --max-output-tokens (CLI defaults; where the configured value lands)
    ("D7", "cli.max_tokens_default", 4000, None),
    ("D7", "max_tokens.lands_in", "retrieval", "answer"),
    # D8 library id: EvaluationPipeline with no context7_id (the `orchestrate` path without
    # --context7-id). `benchmark run` passes the registry's context7_id, so it is not this row.
    ("D8", "library_id", "registry/lib", "registry/lib"),
    # judge calls (D2 until step 4c): both judge q-empty's plain-prompt docs-arm answer, so all 12
    ("shared", "judge.calls", 12, 12),
    # statistics: the 6 paired deltas on both (5 on P until step 4c, q-empty had none).
    # Both get a sign-flip p, and neither a verdict: 5 changed pairs, where p cannot go below 0.05.
    ("shared", "stats.delta_mean", 16.67, 16.67),
    ("shared", "stats.pairs", 6, 6),
    ("shared", "significance.n", 6, 6),
    # D9: P's test is `report eval`'s significance_test, uncorrected; A's corrects across its arms
    ("D9", "significance.correction", None, "holm"),
    ("shared", "significance.significant", None, None),
    # what the judge sees per case (D2, D5 until step 4c): no docs, reranker raises and ground-truth chunk
    (
        "shared",
        "judge.contexts.q-empty",
        ("(No documentation retrieved)",),
        ("(No documentation retrieved)",),
    ),
    (
        "shared",
        "judge.contexts.q-rerank",
        ("(No documentation retrieved)", ("docs", "Passage", 3, True)),
        ("(No documentation retrieved)", ("docs", "Passage", 3, True)),
    ),
    (
        "shared",
        "judge.contexts.q-gt",
        ("(No documentation retrieved)", ("docs", "Passage", 3, True)),
        ("(No documentation retrieved)", ("docs", "Passage", 3, True)),
    ),
    # what the judge is handed as ground truth: the q-gt chunk on both stacks, None on the rest
    ("shared", "judge.ground_truth.q-gt", (GROUND_TRUTH_CHUNK,), (GROUND_TRUTH_CHUNK,)),
    ("shared", "judge.ground_truth.others", (None,), (None,)),
    # Per-question deltas feeding the statistics. q-empty is 0 on both (no delta on P until step 4c:
    # no with-docs judgement, D2). q-rerank falls back to the raw docs on both (20).
    (
        "shared",
        "delta.per_question",
        (
            ("q-docs", 20.0),
            ("q-docs-2", 20.0),
            ("q-docs-3", 20.0),
            ("q-empty", 0.0),
            ("q-gt", 20.0),
            ("q-rerank", 20.0),
        ),
        (
            ("q-docs", 20.0),
            ("q-docs-2", 20.0),
            ("q-docs-3", 20.0),
            ("q-empty", 0.0),
            ("q-gt", 20.0),
            ("q-rerank", 20.0),
        ),
    ),
    # only in one stack, intended. P writes answers.v1 through the arms adapter, which has no room
    # for the arms run's cost_summary.
    ("only", "record.shape", "with_docs/without_docs", "arms"),
    ("only", "artifact.cost_summary", False, True),
    # P counted its docs' characters until step 4c; ArmRunner does not (arms.v1 has no field for it)
    ("shared", "answer.token_usage.context_chars", False, False),
    # #228 step 2 stamp (v3 since step 3, v4 since step 4c): the answers artifact carries method_version;
    # the arms artifact does not, as arms run's method did not change
    ("only", "artifact.method_version", 4, None),
)


def _subparser(*words: str) -> argparse.ArgumentParser:
    from dokimi.cli import build_parser

    parser = build_parser()
    for word in words:
        action = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
        parser = action.choices[word]
    return parser


def _has_option(parser: argparse.ArgumentParser, flag: str) -> bool:
    return any(flag in a.option_strings for a in parser._actions)


def _default_or_absent(parser: argparse.ArgumentParser, dest: str) -> Any:
    """The default of the option that stores ``dest``, or "absent" when no option stores it.

    Matched by dest, not by spelling: the token flags are renamed per leaf
    (``--retrieval-tokens`` or ``--max-output-tokens``) and keep their dest.
    """
    if not any(a.dest == dest for a in parser._actions):
        return "absent"
    return parser.get_default(dest)


def _all_answer_requests(obs: Observed):
    out = []
    for q in QUESTIONS:
        out.extend(answer_calls(obs, q["question"]))
    return out


def _kinds(obs: Observed, qid: str) -> Tuple[str, ...]:
    """The kinds of the answer calls for one question, sorted: P asks the docs arm first, A the baseline."""
    return tuple(sorted(kind for kind, _ in answer_calls(obs, QTEXT[qid])))


def _docs_context(obs: Observed, question: str) -> Dict[str, Any]:
    docs = [
        c for c in judge_context_strings(obs, question) if not c.startswith("(No documentation")
    ]
    assert len(docs) == 1, docs
    return context_shape(docs[0], question)


def _baseline_context(obs: Observed, question: str) -> str:
    sentinel = [
        c for c in judge_context_strings(obs, question) if c.startswith("(No documentation")
    ]
    assert len(sentinel) == 1, sentinel
    return sentinel[0]


def _context_kinds(obs: Observed, question: str) -> Tuple[Any, ...]:
    """Each distinct judge context: a sentinel string verbatim, or ("docs", opening, chunks, first passage whole)."""
    kinds = []
    for c in judge_context_strings(obs, question):
        if c.startswith("(No documentation"):
            kinds.append(c)
        else:
            shape = context_shape(c, question)
            kinds.append(("docs", shape["starts_with"], shape["chunks"], shape["whole_passage"]))
    return tuple(sorted(kinds, key=repr))


def _judge_ground_truths(obs: Observed, question: str) -> Tuple[Any, ...]:
    """The distinct ``ground_truth`` values the judge was handed for one question."""
    return tuple(sorted({j.get("ground_truth") for j in judge_inputs_for(obs, question)}, key=repr))


def _judge_ground_truths_elsewhere(obs: Observed) -> Tuple[Any, ...]:
    """The distinct ``ground_truth`` values the judge was handed for every other question."""
    seen = set()
    for q in QUESTIONS:
        if q["question"] != GROUND_TRUTH_QUERY:
            seen |= {j.get("ground_truth") for j in judge_inputs_for(obs, q["question"])}
    return tuple(sorted(seen, key=repr))


def _where_4000_lands(obs: Observed) -> str:
    """Every place the configured 4000 reached: doc-source retrieval and/or the model answer call.

    Returns the places sorted and joined with "+", or "neither".
    """
    retrieval = {c["max_tokens"] for c in obs.client.calls}
    answer = {request_shape(r)["max_tokens"] for _, r in _all_answer_requests(obs)}
    places = [name for name, seen in (("answer", answer), ("retrieval", retrieval)) if 4000 in seen]
    return "+".join(places) if places else "neither"


def _observe(tmp_path: Path, provider_calls) -> Dict[str, Tuple[Any, Any]]:
    from dokimi.eval.arms_run import resolve_doc_library_id
    from dokimi.registry import ProductRegistry
    from dokimi.treatments.arms import DocTreatment

    registry_path = tmp_path / "products.yaml"
    registry_path.write_text(
        f"products:\n  {PRODUCT}:\n    name: Fixture library\n"
        f"    description: fixture\n    context7_id: {REGISTRY_ID}\n",
        encoding="utf-8",
    )
    registry = ProductRegistry(registry_path)

    with pytest.MonkeyPatch.context() as mp:
        p = run_stack_p(mp, tmp_path / "p", provider_calls)
    with pytest.MonkeyPatch.context() as mp:
        a = run_stack_a(mp, tmp_path / "a", provider_calls)
    with pytest.MonkeyPatch.context() as mp:
        # Stack A's docs arm with Stack P's retrieval budget, for the retrieval request rows
        a_budget = run_stack_a(
            mp, tmp_path / "a-budget", provider_calls, retrieval_tokens=4000, questions=QUESTIONS[:1]
        )
    with pytest.MonkeyPatch.context() as mp:
        p_noid = run_stack_p(
            mp,
            tmp_path / "p-noid",
            provider_calls,
            context7_id=None,
            questions=QUESTIONS[:1],
            registry=registry,
        )

    a_lib = resolve_doc_library_id(
        [DocTreatment(a.client, name="docs", top_k=3, reranker=a.reranker)],
        PRODUCT,
        registry=ProductRegistry(registry_path),
    )

    p_all = _all_answer_requests(p)
    a_all = _all_answer_requests(a)
    p_docs = [r for k, r in p_all if k == "docs"]
    a_docs = [r for k, r in a_all if k == "docs"]
    p_plain = [r for k, r in p_all if k == "plain"]
    a_plain = [r for k, r in a_all if k == "plain"]

    def prompt_field(reqs, field):
        return distinct([prompt_shape(llm.prompt_text(r))[field] for r in reqs])

    def sampling(pairs, field):
        return distinct([request_shape(r)[field] for _, r in pairs])

    p_rec_empty = answer_record(p, "q-empty")
    p_rec_docs = answer_record(p, "q-docs")
    a_rec_docs = answer_record(a, "q-docs")
    a_rec_empty = answer_record(a, "q-empty")
    p_rec_rerank = answer_record(p, "q-rerank")
    a_rec_rerank = answer_record(a, "q-rerank")

    cli_run_p = _subparser("benchmark", "run")
    cli_run_a = _subparser("arms", "run")

    sig_p = _significance_p(p)
    sig_a = a.artifact["summary"]["per_arm"]["docs"]["significance"]
    paired_p = _paired_deltas(p)

    return {
        "retrieval.count": (len(p.client.calls), len(a.client.calls)),
        "judge.calls": (len(p.judge_inputs), len(a.judge_inputs)),
        "reranker.calls": (len(p.reranker.calls), len(a.reranker.calls)),
        "answer.roles": (sampling(p_all, "roles"), sampling(a_all, "roles")),
        "answer.system": (sampling(p_all, "system"), sampling(a_all, "system")),
        "answer.cache_blocks": (sampling(p_all, "cache_blocks"), sampling(a_all, "cache_blocks")),
        "stats.delta_mean": (round(sum(paired_p) / len(paired_p), 2), sig_a["delta_mean"]),
        "stats.pairs": (len(paired_p), sig_a["n"]),
        "retrieval.passed": (
            distinct([c["passed"] for c in p.client.calls]),
            distinct([c["passed"] for c in a_budget.client.calls]),
        ),
        "retrieval.max_results": (
            distinct([c["max_results"] for c in p.client.calls]),
            distinct([c["max_results"] for c in a_budget.client.calls]),
        ),
        "retrieval.max_tokens": (
            distinct([c["max_tokens"] for c in p.client.calls]),
            distinct([c["max_tokens"] for c in a_budget.client.calls]),
        ),
        "retrieval.max_tokens.unset_on_a": (
            distinct([c["max_tokens"] for c in p.client.calls]),
            distinct([c["max_tokens"] for c in a.client.calls]),
        ),
        "empty.answer_kinds": (_kinds(p, "q-empty"), _kinds(a, "q-empty")),
        "empty.with_docs_answer": (
            classify_answer(docs_block(p, p_rec_empty)["answer"]),
            classify_answer(docs_block(a, a_rec_empty)["answer"]),
        ),
        "rerank.answer_kinds": (_kinds(p, "q-rerank"), _kinds(a, "q-rerank")),
        "rerank.with_docs_answer": (
            classify_answer(docs_block(p, p_rec_rerank)["answer"]),
            classify_answer(docs_block(a, a_rec_rerank)["answer"]),
        ),
        "answer.max_tokens": (sampling(p_all, "max_tokens"), sampling(a_all, "max_tokens")),
        "answer.temperature": (sampling(p_all, "temperature"), sampling(a_all, "temperature")),
        "answer.seed": (sampling(p_all, "seed"), sampling(a_all, "seed")),
        "docs_prompt.first_line": (
            prompt_field(p_docs, "first_line"),
            prompt_field(a_docs, "first_line"),
        ),
        "docs_prompt.order": (prompt_field(p_docs, "order"), prompt_field(a_docs, "order")),
        "docs_prompt.guidance": (
            prompt_field(p_docs, "guidance"),
            prompt_field(a_docs, "guidance"),
        ),
        "plain_prompt.first_line": (
            prompt_field(p_plain, "first_line"),
            prompt_field(a_plain, "first_line"),
        ),
        "judge.docs_context.q-docs": (_docs_context(p, DOCS_QUERY), _docs_context(a, DOCS_QUERY)),
        "judge.baseline_context.q-docs": (
            _baseline_context(p, DOCS_QUERY),
            _baseline_context(a, DOCS_QUERY),
        ),
        "cli.judge_temperature_flag": (
            _has_option(cli_run_p, "--judge-temperature"),
            _has_option(cli_run_a, "--judge-temperature"),
        ),
        "cli.max_tokens_default": (
            _default_or_absent(cli_run_p, "max_tokens"),
            _default_or_absent(cli_run_a, "max_tokens"),
        ),
        "max_tokens.lands_in": (_where_4000_lands(p), _where_4000_lands(a)),
        "library_id": (p_noid.client.calls[0]["library_id"], a_lib),
        # None only where the paired test has fewer than 2 pairs
        "significance.n": (sig_p["n"] if sig_p else None, sig_a["n"]),
        "significance.correction": (
            sig_p.get("correction") if sig_p else None,
            sig_a.get("correction"),
        ),
        "significance.significant": (
            sig_p["significant"] if sig_p else None,
            sig_a["significant"],
        ),
        "record.shape": (_record_shape(p_rec_empty), _record_shape(a_rec_empty)),
        "answer.token_usage.context_chars": (
            "context_chars" in docs_block(p, p_rec_docs)["token_usage"],
            "context_chars" in docs_block(a, a_rec_docs)["token_usage"],
        ),
        "artifact.cost_summary": ("cost_summary" in p.artifact, "cost_summary" in a.artifact),
        "artifact.method_version": (p.artifact.get("method_version"), a.artifact.get("method_version")),
        "judge.contexts.q-empty": (_context_kinds(p, EMPTY_QUERY), _context_kinds(a, EMPTY_QUERY)),
        "judge.contexts.q-rerank": (
            _context_kinds(p, RERANK_QUERY),
            _context_kinds(a, RERANK_QUERY),
        ),
        "judge.contexts.q-gt": (
            _context_kinds(p, GROUND_TRUTH_QUERY),
            _context_kinds(a, GROUND_TRUTH_QUERY),
        ),
        "judge.ground_truth.q-gt": (
            _judge_ground_truths(p, GROUND_TRUTH_QUERY),
            _judge_ground_truths(a, GROUND_TRUTH_QUERY),
        ),
        "judge.ground_truth.others": (
            _judge_ground_truths_elsewhere(p),
            _judge_ground_truths_elsewhere(a),
        ),
        "delta.per_question": (
            tuple(sorted((e["question_id"], e["delta"]) for e in p.evaluations)),
            # Stack A's judge.score_answer deltas: the "docs" arm against the "baseline" arm
            tuple(
                sorted(
                    (r["question_id"], r["deltas_vs_baseline"].get("docs")) for r in a.evaluations
                )
            ),
        ),
    }


def _significance_p(obs: Observed) -> Optional[Dict[str, Any]]:
    """Stack P's paired test; None when it does not run (fewer than 2 pairs)."""
    from dokimi.report.eval_report import significance_test

    return significance_test(obs.evaluations)


def _paired_deltas(obs: Observed) -> List[float]:
    """The deltas of the questions both arms were judged on."""
    return [e["delta"] for e in obs.evaluations if e.get("delta") is not None]


def _record_shape(rec: Dict[str, Any]) -> str:
    return "arms" if "arms" in rec else "with_docs/without_docs"


def test_both_stacks_match_pinned_values(tmp_path, provider_calls):
    observed = _observe(tmp_path, provider_calls)
    mismatches = []
    for diff, key, p_expected, a_expected in PINNED:
        if key not in observed:
            mismatches.append(f"{diff} {key}: no observation (typo in PINNED?)")
            continue
        got_p, got_a = observed[key]
        if (got_p, got_a) != (p_expected, a_expected):
            mismatches.append(
                f"{diff} {key}: P pinned {p_expected!r}, got {got_p!r}; "
                f"A pinned {a_expected!r}, got {got_a!r}"
            )
    assert not mismatches, "\n".join(mismatches)


def test_table_covers_every_difference():
    labels = {diff for diff, *_ in PINNED}
    assert DIFFERENCES - set(RESOLVED) <= labels, DIFFERENCES - set(RESOLVED) - labels
    assert not labels & set(RESOLVED), labels & set(RESOLVED)
