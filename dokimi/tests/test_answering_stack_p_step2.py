# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Wiring checks for the Stack P fixes of #228 step 2.

The parity table in ``test_answering_stack_parity.py`` pins what each fix changes
in numbers. These tests cover the parts that table cannot see: the value a flag
parses to, and where it lands.
"""

import pytest

from dokimi.commands.pipeline_run import PipelineCell
from tests.test_answering_stack_parity import _subparser


@pytest.fixture(autouse=True)
def _provider_keys(monkeypatch):
    """#967: `benchmark run|batch` refuse a missing key, so these tests hold one."""
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")


class _FakePipeline:
    """Stands in for EvaluationPipeline: records the settings ``benchmark run`` builds it with."""

    built: list = []

    def __init__(self, settings):
        kwargs = vars(settings)
        _FakePipeline.built.append(kwargs)
        self.answers_path = kwargs["output_dir"] / "answers" / f"{kwargs['product_key']}.json"

    def run(self, concurrency, checkpoint=None):
        return {"steps": {}}


@pytest.mark.parametrize("extra, runs", [([], 1), (["--reps", "2"], 2)], ids=["single-run", "multi-run"])
def test_benchmark_run_hands_the_judge_flags_to_the_pipeline(monkeypatch, tmp_path, extra, runs):
    """The real handler runs; only the pipeline is faked. Both flags reach it in every mode."""
    from dokimi.commands import benchmark
    from dokimi import orchestrator

    _FakePipeline.built = []
    monkeypatch.setattr(orchestrator, "EvaluationPipeline", _FakePipeline)
    args = _subparser("benchmark", "run").parse_args(
        ["--library", "onetbb", "--out-dir", str(tmp_path), "--judge-temperature", "1",
         "--judge-placeholder", *extra]
    )

    benchmark.cmd_benchmark_run(args)

    assert len(_FakePipeline.built) == runs
    for kwargs in _FakePipeline.built:
        assert kwargs["judge_temperature"] == 1.0
        assert kwargs["judge_placeholder"] is True
        # #1004: the answered questions are kept while it answers, in a checkpoint the run directory can copy
        assert kwargs["checkpoint"].__func__ is PipelineCell.checkpoint


def test_benchmark_run_leaves_the_judge_flags_off_when_not_given(monkeypatch, tmp_path):
    from dokimi.commands import benchmark
    from dokimi import orchestrator

    _FakePipeline.built = []
    monkeypatch.setattr(orchestrator, "EvaluationPipeline", _FakePipeline)
    args = _subparser("benchmark", "run").parse_args(["--library", "onetbb", "--out-dir", str(tmp_path)])

    benchmark.cmd_benchmark_run(args)

    (kwargs,) = _FakePipeline.built
    assert kwargs["judge_temperature"] is None
    assert kwargs["judge_placeholder"] is False


def test_benchmark_run_judge_temperature_defaults_to_provider_default():
    args = _subparser("benchmark", "run").parse_args(["--library", "onetbb"])
    assert args.judge_temperature is None


def test_judge_placeholder_flag_is_off_by_default_and_parses_when_given():
    run = _subparser("benchmark", "run")
    assert run.parse_args(["--library", "onetbb"]).judge_placeholder is False
    assert run.parse_args(["--library", "onetbb", "--judge-placeholder"]).judge_placeholder is True


def test_judge_placeholder_flag_has_no_effect_on_the_pipeline_and_says_so(monkeypatch, tmp_path, provider_calls,
                                                                          caplog):
    """#228 step 4c: the pipeline writes no placeholder any more. q-empty's docs arm answers with the plain
    prompt and is judged with or without the flag: all 12 answers are judged either way."""
    from tests.answering_stack_parity import run_stack_p

    with pytest.MonkeyPatch.context() as mp:
        default = run_stack_p(mp, tmp_path / "default", provider_calls)
    with pytest.MonkeyPatch.context() as mp:
        flagged = run_stack_p(mp, tmp_path / "flagged", provider_calls, judge_placeholder=True)

    assert len(default.judge_inputs) == len(flagged.judge_inputs) == 12
    assert default.evaluations == flagged.evaluations
    assert [r.message for r in caplog.records if "--judge-placeholder" in r.message] == [
        "--judge-placeholder has no effect: a question with no document found is answered with the plain "
        "prompt in the context arm and judged"]


def test_eval_output_is_stamped_with_the_method_version(monkeypatch):
    """``Judge.evaluate_answers`` (``eval score``) is still the answerer's method, v3; the pipeline's is v4."""
    from dokimi.defaults import ANSWERER_METHOD_VERSION
    from dokimi.eval.judge import Judge

    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    out = Judge(model="gpt-x", provider="openai")._build_evaluation_output([])
    assert out["method_version"] == ANSWERER_METHOD_VERSION == 3


def test_eval_output_says_whether_the_placeholder_was_judged(monkeypatch):
    """The two modes give different numbers on the same answers under one method_version."""
    from tests.artifact_fixtures import artifact_fixture
    from dokimi.eval.judge import Judge

    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    default = Judge(model="gpt-x", provider="openai")._build_evaluation_output([])
    opted_in = Judge(model="gpt-x", provider="openai", judge_placeholder=True)._build_evaluation_output([])

    assert default["judge_placeholder"] is False
    assert opted_in["judge_placeholder"] is True
    artifact_fixture("eval", opted_in)  # eval.v1 declares the key
