# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``answers generate`` answers through the pipeline's ``ArmRunner`` arms (#228 step 6).

On the parity fixture of ``test_answering_stack_parity.py`` the command makes the retrieval requests and
the answer calls ``evaluate`` makes, and writes the answers file ``evaluate`` writes; it never builds the
``Answerer``. ``eval score`` still reads the answers files the ``Answerer`` wrote (method version 3), and
warns only for the new ones, whose method its judge does not share.
"""

from __future__ import annotations

import json

import pytest

import dokimi.mcp.factory
from dokimi.cli import build_parser
from dokimi.defaults import ANSWERING_METHOD_VERSION
from tests.answering_stack_parity import (
    ANSWER_MODEL,
    ANSWER_PROVIDER,
    LIBRARY_ID,
    PRODUCT,
    QUESTIONS,
    TOP_K,
    Observed,
    RecordingDocClient,
    StubReranker,
    _requests_since,
    answer_with_canned_reply,
    install_common,
    run_stack_p,
)
from tests.test_eval_score_method_version import judge_calls  # noqa: F401 - the fixture eval score's judge needs


def _unreached(*args, **kwargs):
    raise AssertionError("answers generate built the Answerer")


def _answers_generate(monkeypatch, tmp_path, provider_calls) -> Observed:
    """``answers generate`` on the parity fixture, with the pipeline's settings, through the CLI parser."""
    from dokimi.eval.answerer import Answerer

    client, reranker = RecordingDocClient(), StubReranker()
    install_common(monkeypatch, client, reranker)
    answer_with_canned_reply(provider_calls)
    monkeypatch.setattr(dokimi.mcp.factory, "create_doc_source_client", lambda source: client)
    monkeypatch.setattr(Answerer, "__init__", _unreached)
    monkeypatch.setattr("dokimi.config.runtime_config_path", lambda: tmp_path / "absent.yaml")
    tmp_path.mkdir(parents=True, exist_ok=True)
    questions = tmp_path / "questions.json"
    questions.write_text(json.dumps({"questions": QUESTIONS}), encoding="utf-8")
    out = tmp_path / "answers.json"
    args = build_parser().parse_args([
        "answers", "generate", "--product", PRODUCT, "--questions", str(questions), "--context7-id", LIBRARY_ID,
        "--model", f"{ANSWER_PROVIDER}/{ANSWER_MODEL}", "--top-k", str(TOP_K), "--retrieval-tokens", "4000",
        "--concurrency", "1", "--out", str(out),
    ])
    mark = len(provider_calls.calls)
    args.func(args)
    artifact = json.loads(out.read_text(encoding="utf-8"))
    return Observed(stack="answers generate", client=client, reranker=reranker, answers=artifact["answers"],
                    artifact=artifact, requests=_requests_since(provider_calls, mark))


def _without_time(artifact: dict) -> dict:
    return {k: v for k, v in artifact.items() if k != "generated_at"}


def test_answers_generate_answers_as_the_pipeline_does(monkeypatch, tmp_path, provider_calls):
    """Before #228 step 6 the Answerer's prompts, placeholder and 200-character snippets made another file."""
    with pytest.MonkeyPatch.context() as mp:
        pipeline = run_stack_p(mp, tmp_path / "p", provider_calls)
    with pytest.MonkeyPatch.context() as mp:
        generated = _answers_generate(mp, tmp_path / "g", provider_calls)

    assert generated.client.calls == pipeline.client.calls  # the same retrieval requests
    assert [req for _, req in generated.requests] == [req for _, req in pipeline.requests[:len(generated.requests)]]
    assert len(generated.requests) == 2 * len(QUESTIONS)  # a baseline and a docs answer per question, no judge
    assert _without_time(generated.artifact) == _without_time(pipeline.artifact)
    assert generated.artifact["method_version"] == ANSWERING_METHOD_VERSION


# An answers file as the Answerer wrote it (method version 3): its token usage summary, 200-character snippets and
# the placeholder of a question with no docs found, which the arms adapter never writes.
ANSWERER_FILE = {
    "generated_at": "2026-12-01T00:00:00Z", "method_version": 3, "run_intent": "paired", "model": "m",
    "provider": "openai", "total_questions": 2,
    "token_usage_summary": {"prompt_tokens": 30, "completion_tokens": 6, "total_tokens": 36},
    "answers": [
        {"question_id": "q1", "question_text": "How do I split a loop?", "library_name": "lib",
         "with_docs": {"answer": "Use parallel_for.", "model": "m", "doc_source": "docs/loop.md",
                       "retrieved_docs": [{"source": "docs/loop.md", "snippet": "parallel_for...",
                                           "relevance_score": 0.9}],
                       "token_usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12,
                                       "context_chars": 400}},
         "without_docs": {"answer": "Use a thread pool.", "model": "m"}},
        {"question_id": "q2", "question_text": "How do I size a task arena?", "library_name": "lib",
         "with_docs": {"answer": "[FALLBACK: No relevant documentation found]", "model": "m",
                       "doc_source": "fallback_none", "retrieved_docs": []},
         "without_docs": {"answer": "Pass a concurrency.", "model": "m"}},
    ],
}


def _eval_score(tmp_path, answers_doc: dict) -> dict:
    answers = tmp_path / "scored-answers.json"
    answers.write_text(json.dumps(answers_doc), encoding="utf-8")
    out = tmp_path / "eval.json"
    args = build_parser().parse_args(["eval", "score", "pointwise", "--product", "L", "--answers", str(answers),
                                      "--out", str(out), "--concurrency", "1",
                                      "--judge", "amazon-bedrock/us.anthropic.x"])
    args.func(args)
    return json.loads(out.read_text(encoding="utf-8"))


def _generated_file(monkeypatch, tmp_path) -> dict:
    """A file ``answers generate`` writes now: two questions, both arms answered."""
    from tests.test_answers_command import _args, _stub_generate

    _stub_generate(monkeypatch, tmp_path)
    out = tmp_path / "generated.json"
    from dokimi.commands import answers

    answers.cmd_answers_generate(_args(output=str(out)))
    return json.loads(out.read_text(encoding="utf-8"))


@pytest.mark.parametrize("written_by", ["answerer", "shared stack"])
def test_eval_score_reads_answers_files_of_either_method(monkeypatch, tmp_path, judge_calls, capsys,  # noqa: F811
                                                         written_by):
    """The Answerer's files (version 3) are judged as before; a new file warns that this judge's method differs."""
    doc = ANSWERER_FILE if written_by == "answerer" else _generated_file(monkeypatch, tmp_path)
    capsys.readouterr()

    out = _eval_score(tmp_path, doc)

    # Both arms of both questions; not the Answerer's placeholder for q2's docs, which is judged only on request.
    old = written_by == "answerer"
    assert len(judge_calls) == (3 if old else 4)
    assert [(e["question_id"], e["delta"]) for e in out["evaluations"]] == [("q1", 0), ("q2", None if old else 0)]
    assert out["method_version"] == doc["method_version"] == {"answerer": 3, "shared stack": 4}[written_by]
    warned = "(evaluate, benchmark, answers generate); this judge is the version 3 one" in capsys.readouterr().err
    assert warned is (written_by == "shared stack")
