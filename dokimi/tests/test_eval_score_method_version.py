# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval score pointwise`` stamps the eval artifact with the method version of the answers it judged."""

import json
from types import SimpleNamespace

import pytest

from dokimi.cli import build_parser
from tests.cli_refusal import refusal

GOOD = ('{"reasoning":"r","correctness":80,"completeness":80,"specificity":80,'
        '"code_quality":80,"actionability":80,"aggregate":80}')

ANSWERS = [{"question_id": "Q1", "question_text": "q", "question": "q",
            "with_docs": {"answer": "an answer", "doc_source": "x", "retrieved_docs": ["d"]},
            "without_docs": {"answer": "without docs"}}]

JUDGE = ["--judge", "amazon-bedrock/us.anthropic.x"]


@pytest.fixture
def judge_calls(monkeypatch):
    import litellm

    sent = []

    def completion(**kw):
        sent.append(kw)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=GOOD))],
                               usage=None)

    monkeypatch.setattr(litellm, "completion", completion)
    return sent


def _eval_score(tmp_path, answers_doc):
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps(answers_doc), encoding="utf-8")
    out = tmp_path / "eval.json"
    args = build_parser().parse_args(["eval", "score", "pointwise", "--product", "L", "--answers", str(answers),
                                      "--out", str(out), "--concurrency", "1", *JUDGE])
    args.func(args)
    return json.loads(out.read_text(encoding="utf-8"))


def test_unstamped_answers_are_legacy_so_the_eval_says_version_1(tmp_path, judge_calls):
    """Answers written before the stamp are the legacy method; re-judging them today does not make them version 2."""
    out = _eval_score(tmp_path, ANSWERS)

    assert len(judge_calls) == 2  # both arms judged: the stamp does not change what is judged
    assert out["method_version"] == 1


@pytest.mark.parametrize("version", [1, 2, 3])
def test_stamped_answers_keep_their_method_version(tmp_path, judge_calls, version):
    out = _eval_score(tmp_path, {"method_version": version, "answers": ANSWERS})

    assert out["method_version"] == version


@pytest.mark.parametrize("version, warned", [(3, False), (4, True)])
def test_eval_score_warns_that_a_pipeline_v4_file_is_judged_by_the_v3_judge(tmp_path, judge_calls, capsys, version,
                                                                             warned):
    """#228 step 4c: the stamp stays the answers' own, and the judge that differs from the pipeline's says so."""
    out = _eval_score(tmp_path, {"method_version": version, "answers": ANSWERS})

    assert out["method_version"] == version
    assert ("this judge is the version 3 one (200-character doc snippets)" in capsys.readouterr().err) is warned


def test_the_pipeline_stamps_its_answers_and_eval_with_the_current_version(monkeypatch, tmp_path, provider_calls):
    """#228 step 4c: the pipeline answers and judges through ArmRunner, method version 4, and writes both files.

    It no longer reads an answers file back to judge it (the runner that answered judges), so there is no
    stamp of an earlier file to carry; ``eval score`` above carries one.
    """
    from dokimi.defaults import ANSWERING_METHOD_VERSION
    from tests.answering_stack_parity import run_stack_p

    p = run_stack_p(monkeypatch, tmp_path, provider_calls)
    evaluation = json.loads((tmp_path / "eval" / "fixture-lib.json").read_text(encoding="utf-8"))

    assert p.artifact["method_version"] == evaluation["method_version"] == ANSWERING_METHOD_VERSION == 4


@pytest.mark.parametrize("bad", ["2", True, 3.5, [1], 0, -7])
def test_a_malformed_stamp_exits_2_before_any_judge_call(tmp_path, judge_calls, capsys, bad):
    """main ignored the field; writing it unchecked failed eval validation after paid calls."""
    with refusal() as exc:
        _eval_score(tmp_path, {"method_version": bad, "answers": ANSWERS})

    assert exc.code == 2
    assert judge_calls == []
    assert not (tmp_path / "eval.json").exists()
    assert "method_version must be a positive integer" in capsys.readouterr().err


def test_a_null_stamp_is_legacy(tmp_path, judge_calls):
    assert _eval_score(tmp_path, {"method_version": None, "answers": ANSWERS})["method_version"] == 1


def test_a_rescore_of_pipeline_answers_does_not_pool_with_the_pipeline_eval(monkeypatch, tmp_path, provider_calls,
                                                                             judge_calls):
    """#228 step 4c: both evals carry method version 4, but their judges saw different evidence. The pipeline's
    eval names its judge protocol, the rescore has none, so model_compare's judge-protocol check refuses the pair."""
    from dokimi.report.model_compare import _check_judge_context
    from dokimi.utils import InputError
    from tests.answering_stack_parity import run_stack_p

    run_stack_p(monkeypatch, tmp_path, provider_calls)
    pipeline = json.loads((tmp_path / "eval" / "fixture-lib.json").read_text(encoding="utf-8"))
    answers = json.loads((tmp_path / "answers" / "fixture-lib.json").read_text(encoding="utf-8"))
    rescore = _eval_score(tmp_path, answers)

    assert pipeline["method_version"] == rescore["method_version"] == 4
    assert pipeline["judge_context"] == "treatment_material.v1" and "judge_context" not in rescore
    with pytest.raises(InputError, match="different judge_context"):
        _check_judge_context([("pipeline", pipeline), ("rescore", rescore)], "g")
