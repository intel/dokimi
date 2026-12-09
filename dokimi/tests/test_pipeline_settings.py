# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""EvaluationPipeline takes its inputs as an EvaluationSettings, passed as settings=."""

import inspect
from dataclasses import FrozenInstanceError, fields
from pathlib import Path

import pytest

from dokimi import orchestrator
from dokimi.defaults import (DEFAULT_ANSWER_MODEL, DEFAULT_ANSWER_PROVIDER, DEFAULT_JUDGE_MODEL, DEFAULT_JUDGE_PROVIDER,
                             DEFAULT_RETRIEVAL_TOP_K)
from dokimi.orchestrator import EvaluationPipeline, EvaluationSettings


def test_the_constructor_takes_settings_and_nothing_else():
    params = list(inspect.signature(EvaluationPipeline.__init__).parameters.values())
    assert [p.name for p in params] == ["self", "settings"]
    assert params[1].annotation in (EvaluationSettings, "EvaluationSettings")
    assert params[1].kind is inspect.Parameter.KEYWORD_ONLY


def test_settings_build_the_pipeline(tmp_path):
    pipe = EvaluationPipeline(settings=EvaluationSettings(product="oneTBB", output_dir=tmp_path / "run",
                                                          repo="oneapi-src/oneTBB", description=None, top_k=7))
    assert pipe.product == "oneTBB"
    assert pipe.repo == "oneapi-src/oneTBB"
    assert pipe.output_dir == tmp_path / "run"
    assert pipe.top_k == 7


def test_the_product_key_defaults_to_the_product(tmp_path):
    pipe = EvaluationPipeline(settings=EvaluationSettings(product="oneTBB", output_dir=tmp_path, description="d"))
    assert pipe.product_key == "oneTBB"


def test_the_settings_fields_are_the_settings_keywords():
    names = {f.name for f in fields(EvaluationSettings)}
    assert {"product", "output_dir", "questions_root", "checkpoint", "judge_placeholder"} <= names
    assert "settings" not in names


def test_keyword_fields_are_refused(tmp_path):
    with pytest.raises(TypeError, match="unexpected keyword argument 'product'"):
        EvaluationPipeline(product="oneTBB", output_dir=tmp_path, description="d")


def test_positional_fields_are_refused(tmp_path):
    with pytest.raises(TypeError, match="positional argument"):
        EvaluationPipeline("oneTBB", tmp_path, "oneapi-src/oneTBB", None)


def test_positional_settings_are_refused(tmp_path):
    with pytest.raises(TypeError, match="positional argument"):
        EvaluationPipeline(EvaluationSettings(product="oneTBB", output_dir=tmp_path, description="d"))


def test_settings_is_required():
    with pytest.raises(TypeError, match="missing 1 required keyword-only argument: 'settings'"):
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


def test_settings_keep_the_previous_constructor_defaults(tmp_path):
    settings = EvaluationSettings(product="oneTBB", output_dir=tmp_path)
    assert vars(settings) == {
        "product": "oneTBB", "output_dir": tmp_path, "repo": None, "description": None,
        "custom_questions_path": None, "model": DEFAULT_ANSWER_MODEL, "provider": DEFAULT_ANSWER_PROVIDER,
        "judge_model": DEFAULT_JUDGE_MODEL, "judge_provider": DEFAULT_JUDGE_PROVIDER, "judge_temperature": None,
        "personas_count": 5, "questions_per_topic": 2, "top_k": DEFAULT_RETRIEVAL_TOP_K, "rerank_threshold": 0.3,
        "debug_retrieval": False, "doc_source": "context7", "context7_id": None, "max_tokens_per_question": 4000,
        "force_regen": False, "questions_from": None, "product_key": None, "questions_root": None,
        "registry": None, "judge_placeholder": False, "checkpoint": None,
    }


def test_settings_are_frozen(tmp_path):
    settings = EvaluationSettings(product="oneTBB", output_dir=tmp_path)
    with pytest.raises(FrozenInstanceError):
        settings.product = "other"


def test_settings_are_publicly_exported():
    assert "EvaluationSettings" in orchestrator.__all__
