# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""EvaluationPipeline takes its inputs as an EvaluationSettings, passed as settings=."""

import inspect
from dataclasses import fields
from pathlib import Path

import pytest

from dokimi.orchestrator import EvaluationPipeline, EvaluationSettings


def _attrs(pipe):
    return {k: v for k, v in sorted(vars(pipe).items()) if not callable(v)}


def test_the_constructor_takes_settings_and_nothing_else():
    params = list(inspect.signature(EvaluationPipeline.__init__).parameters.values())
    assert [p.name for p in params] == ["self", "settings"]
    assert params[1].annotation in (EvaluationSettings, "EvaluationSettings")


def test_settings_build_the_pipeline(tmp_path):
    pipe = EvaluationPipeline(settings=EvaluationSettings(product="oneTBB", output_dir=tmp_path / "run",
                                                          repo="oneapi-src/oneTBB", description=None, top_k=7))
    assert pipe.product == "oneTBB"
    assert pipe.repo == "oneapi-src/oneTBB"
    assert pipe.output_dir == tmp_path / "run"


def test_the_product_key_defaults_to_the_product(tmp_path):
    pipe = EvaluationPipeline(settings=EvaluationSettings(product="oneTBB", output_dir=tmp_path, description="d"))
    assert pipe.product_key == "oneTBB"


def test_the_settings_fields_are_the_settings_keywords():
    names = {f.name for f in fields(EvaluationSettings)}
    assert {"product", "output_dir", "questions_root", "checkpoint", "judge_placeholder"} <= names


def test_keyword_fields_are_refused(tmp_path):
    with pytest.raises(TypeError, match="unexpected keyword argument 'product'"):
        EvaluationPipeline(product="oneTBB", output_dir=tmp_path, description="d")


def test_positional_fields_are_refused(tmp_path):
    with pytest.raises(TypeError, match="positional argument"):
        EvaluationPipeline("oneTBB", tmp_path, "oneapi-src/oneTBB", None)


def test_settings_is_required():
    with pytest.raises(TypeError, match="missing 1 required positional argument: 'settings'"):
        EvaluationPipeline()


@pytest.mark.parametrize(("value", "type_name"), [
    ({"product": "oneTBB", "output_dir": "run", "description": "d"}, "dict"),
    (None, "NoneType"),
])
def test_settings_that_is_not_an_evaluation_settings_is_refused(value, type_name):
    with pytest.raises(TypeError) as exc:
        EvaluationPipeline(settings=value)
    assert str(exc.value) == (f"EvaluationPipeline.__init__() settings must be an EvaluationSettings, "
                              f"not {type_name}")


def test_a_run_with_neither_repo_nor_description_is_refused(tmp_path):
    with pytest.raises(ValueError, match="Either 'repo' or 'description' must be provided"):
        EvaluationPipeline(settings=EvaluationSettings(product="oneTBB", output_dir=Path(tmp_path)))


def test_the_settings_are_not_stored_on_the_pipeline(tmp_path):
    pipe = EvaluationPipeline(settings=EvaluationSettings(product="oneTBB", output_dir=Path(tmp_path), description="d"))
    assert not any(isinstance(v, EvaluationSettings) for v in vars(pipe).values())
