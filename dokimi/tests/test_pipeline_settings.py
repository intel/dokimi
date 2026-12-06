# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""EvaluationPipeline takes its inputs as an EvaluationSettings, or as the same fields as keywords."""

from dataclasses import fields
from pathlib import Path

import pytest

from dokimi.orchestrator import EvaluationPipeline, EvaluationSettings


def _attrs(pipe):
    return {k: v for k, v in sorted(vars(pipe).items()) if not callable(v)}


def test_settings_and_keywords_build_the_same_pipeline(tmp_path):
    kwargs = dict(product="oneTBB", output_dir=tmp_path / "run", description="d", model="m", top_k=7)
    by_keywords = EvaluationPipeline(**kwargs)
    by_settings = EvaluationPipeline(settings=EvaluationSettings(**kwargs))
    assert _attrs(by_settings) == _attrs(by_keywords)


def test_positional_arguments_fill_the_fields_in_order(tmp_path):
    by_position = EvaluationPipeline("oneTBB", tmp_path / "run", "oneapi-src/oneTBB", description=None)
    by_keyword = EvaluationPipeline(product="oneTBB", output_dir=tmp_path / "run", repo="oneapi-src/oneTBB",
                                    description=None)
    assert _attrs(by_position) == _attrs(by_keyword)


def test_a_positional_argument_repeated_as_a_keyword_is_refused(tmp_path):
    with pytest.raises(TypeError) as exc:
        EvaluationPipeline("oneTBB", tmp_path, product="x", description="d")
    assert str(exc.value) == "EvaluationPipeline.__init__() got multiple values for argument 'product'"


@pytest.mark.parametrize(("kwargs", "message"), [
    ({"product": "other"}, "got multiple values for argument 'product'"),
    ({"bogus": True}, "got an unexpected keyword argument 'bogus'"),
])
def test_constructor_reports_bad_keywords_before_excess_positional_arguments(kwargs, message):
    with pytest.raises(TypeError) as exc:
        EvaluationPipeline(*([None] * 26), **kwargs)
    assert str(exc.value) == f"EvaluationPipeline.__init__() {message}"


def test_the_settings_fields_are_the_constructor_keywords():
    names = {f.name for f in fields(EvaluationSettings)}
    assert {"product", "output_dir", "questions_root", "checkpoint", "judge_placeholder"} <= names
    assert "settings" not in names


def test_settings_and_keywords_together_are_refused(tmp_path):
    settings = EvaluationSettings(product="oneTBB", output_dir=tmp_path, description="d")
    with pytest.raises(TypeError, match="takes settings or keyword arguments, not both"):
        EvaluationPipeline(settings=settings, model="m")


def test_an_unknown_keyword_is_refused_under_the_pipeline_name(tmp_path):
    with pytest.raises(TypeError) as exc:
        EvaluationPipeline(product="oneTBB", output_dir=tmp_path, description="d", bogus=1)
    assert str(exc.value) == "EvaluationPipeline.__init__() got an unexpected keyword argument 'bogus'"


def test_a_missing_required_field_is_refused_under_the_pipeline_name(tmp_path):
    with pytest.raises(TypeError) as exc:
        EvaluationPipeline(output_dir=tmp_path, description="d")
    assert str(exc.value) == "EvaluationPipeline.__init__() missing 1 required positional argument: 'product'"


def test_the_settings_are_not_stored_on_the_pipeline(tmp_path):
    pipe = EvaluationPipeline(settings=EvaluationSettings(product="oneTBB", output_dir=Path(tmp_path), description="d"))
    assert not any(isinstance(v, EvaluationSettings) for v in vars(pipe).values())
