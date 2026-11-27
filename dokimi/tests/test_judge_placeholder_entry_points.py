# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""--judge-placeholder reaches the judge of ``eval score``; ``evaluate`` has no placeholder to judge (#228 step 4c)."""

import json
from types import SimpleNamespace

import pytest

from dokimi.cli import build_parser

GOOD = ('{"reasoning":"r","correctness":80,"completeness":80,"specificity":80,'
        '"code_quality":80,"actionability":80,"aggregate":80}')

#: A question whose retrieval missed: the with-docs answer is the no-retrieval placeholder.
ANSWERS = [{"question_id": "Q1", "question_text": "q", "question": "q",
            "with_docs": {"answer": "[FALLBACK: No relevant documentation found]",
                          "doc_source": "fallback_none", "retrieved_docs": []},
            "without_docs": {"answer": "without docs"}}]

JUDGE = ["--judge-provider", "amazon-bedrock", "--judge-model", "us.anthropic.x"]


@pytest.fixture
def requests(monkeypatch):
    import litellm

    sent = []

    def completion(**kw):
        sent.append(kw)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=GOOD))],
                               usage=None)

    monkeypatch.setattr(litellm, "completion", completion)
    return sent


def _run(argv):
    args = build_parser().parse_args(argv)
    args.func(args)


def _eval_score(tmp_path, *flag):
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps(ANSWERS), encoding="utf-8")
    out = tmp_path / "eval.json"
    _run(["eval", "score", "pointwise", "--product", "L", "--answers", str(answers), "--output", str(out),
          "--concurrency", "1", *JUDGE, *flag])
    return json.loads(out.read_text(encoding="utf-8"))


def _evaluate(tmp_path, monkeypatch, *flag):
    from tests.pipeline_fakes import answer_then_judge

    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")  # the default answer provider
    answer_then_judge(monkeypatch)
    with pytest.raises(SystemExit):
        _run(["evaluate", "--product", "L", "--description", "d", "--out-dir", str(tmp_path), *JUDGE, *flag])
    return json.loads((tmp_path / "eval" / "L.json").read_text(encoding="utf-8"))


def test_eval_score_leaves_the_placeholder_unjudged_by_default(tmp_path, requests):
    out = _eval_score(tmp_path)

    assert len(requests) == 1  # the baseline answer only
    assert out["evaluations"][0]["with_docs"] is None
    assert out["judge_placeholder"] is False


def test_eval_score_judge_placeholder_judges_it_and_says_so(tmp_path, requests):
    out = _eval_score(tmp_path, "--judge-placeholder")

    assert len(requests) == 2
    assert out["evaluations"][0]["with_docs"]["aggregate"] == 80
    assert out["judge_placeholder"] is True


@pytest.mark.parametrize("flag", [(), ("--judge-placeholder",)], ids=["default", "flag"])
def test_evaluate_judges_a_retrieval_miss_with_or_without_the_flag(tmp_path, requests, monkeypatch, flag):
    """#228 step 4c: evaluate writes no placeholder. The docs arm answers a miss with the plain prompt, and
    both answers are judged: two answer calls and two judge calls, the flag or not."""
    out = _evaluate(tmp_path, monkeypatch, *flag)

    assert len(requests) == 4
    (row,) = out["evaluations"]
    assert (row["with_docs"]["aggregate"], row["retrieval_hit"]) == (80, False)
    assert "judge_placeholder" not in out
