# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A model name given without its provider takes its own vendor, not the default judge or answer provider."""

from __future__ import annotations

import argparse

import pytest

from dokimi.cli import parse_args
from dokimi.judge_rule import answerers_family
from dokimi.novelty.cost import extractor_provider


@pytest.mark.parametrize(("judge_model", "provider"), [
    ("claude-sonnet-5-5", "anthropic"),
    ("gpt-6.1-sol", "openai"),
    ("o3-mini", "openai"),
])
def test_a_bare_judge_model_takes_its_own_vendor(judge_model, provider):
    args = parse_args(["eval", "score", "pointwise", "--answers", "a.json", "--product", "p",
                       "--judge", judge_model])
    assert (args.judge_model, args.judge_provider) == (judge_model, provider)


def test_an_explicit_judge_provider_is_not_overridden():
    args = parse_args(["eval", "score", "pointwise", "--answers", "a.json", "--product", "p",
                       "--judge", "openai/claude-sonnet-5-5"])
    assert (args.judge_model, args.judge_provider) == ("claude-sonnet-5-5", "openai")


@pytest.mark.parametrize(("extract_model", "fallback", "expected"), [
    ("claude-haiku-5-5", "openai", "anthropic"),
    ("gpt-4o", "anthropic", "openai"),
    ("some-local-model", "openai", "openai"),
    (None, "anthropic", "anthropic"),
])
def test_a_bare_extractor_takes_its_own_vendor(extract_model, fallback, expected):
    args = argparse.Namespace(extract_model=extract_model, extract_provider=None)
    assert extractor_provider(args, fallback) == expected


@pytest.mark.parametrize("extract_model", ["claude-haiku-5-5", "gpt-6.2-sol"])
def test_a_bedrock_run_keeps_a_bare_extractor_on_bedrock(extract_model):
    args = argparse.Namespace(extract_model=extract_model, extract_provider=None)
    assert extractor_provider(args, "amazon-bedrock") == "amazon-bedrock"


@pytest.mark.parametrize(("model", "provider"), [
    ("opus", "claude-cli"),
    ("gpt-4o", "codex-cli"),
    ("gpt-4o", "copilot-cli"),
    ("gpt-4o", "openrouter"),
    ("claude-haiku-5-5", "google-vertex"),
])
def test_a_bare_extractor_keeps_the_cli_or_gateway(model, provider):
    args = argparse.Namespace(extract_model=model, extract_provider=None)
    assert extractor_provider(args, provider) == provider


def test_an_explicit_extractor_provider_wins():
    args = argparse.Namespace(extract_model="claude-haiku-5-5", extract_provider="openrouter")
    assert extractor_provider(args, "openai") == "openrouter"


@pytest.mark.parametrize(("answerer", "judge", "same"), [
    ("gpt-6.1-sol", "gpt-6.2-sol", True),
    ("claude-haiku-5-5", "gpt-6.2-sol", False),
    ("claude-sonnet-5-5-20260101", "claude-sonnet-5-5", True),
])
def test_the_answerers_family_is_refused_as_judge(answerer, judge, same):
    assert answerers_family(answerer, judge) is same


@pytest.mark.parametrize(("model", "provider"), [
    ("claude-sonnet-5-5", "anthropic"),
    ("gpt-6.1-sol", "openai"),
    ("o1", "openai"),
    ("o3-mini", "openai"),
    ("o4-mini", "openai"),
    ("chatgpt-4o-latest", "openai"),
])
def test_bare_answer_and_ragas_models_take_their_own_provider(model, provider):
    answers = parse_args(["answers", "generate", "--product", "p", "--questions", "q.json",
                          "--model", model, "--ragas-model", model])
    assert (answers.model, answers.provider) == (model, provider)
    assert (answers.ragas_model, answers.ragas_provider) == (model, provider)
    ragas = parse_args(["eval", "score", "ragas", "--answers", "a.json", "--ragas-model", model])
    assert (ragas.ragas_model, ragas.ragas_provider) == (model, provider)


def test_explicit_ragas_provider_keeps_its_own_adapter():
    ragas = parse_args(["eval", "score", "ragas", "--answers", "a.json", "--ragas-provider", "openai",
                        "--ragas-model", "claude-sonnet-5-5"])
    assert ragas.ragas_provider == "openai"


@pytest.mark.parametrize(("flags", "provider"), [
    ([], "openai"),
    (["--judge-provider", "openrouter"], "openrouter"),
    (["--model", "amazon-bedrock/claude-haiku-5-5"], "amazon-bedrock"),
])
def test_a_bare_novelty_judge_infers_its_vendor_only_on_direct_routes(flags, provider):
    from dokimi.novelty.cost import role_models

    args = parse_args(["content", "novelty", "analyze", "--artifact", "x.md", "--judge-model", "gpt-4o", *flags])
    models = role_models(args)
    assert models["judge"] == models["extractor"] == ("gpt-4o", provider)


@pytest.mark.parametrize(("flags", "provider"), [
    ([], "anthropic"),
    (["--escalate-provider", "openai"], "openai"),
    (["--judge", "openai/gpt-4o"], "openai"),
    (["--judge", "openrouter/openai/gpt-4o"], "openrouter"),
])
def test_a_bare_escalation_judge_infers_its_vendor_only_on_direct_routes(flags, provider):
    from dokimi.commands._shared import pairwise_judges

    args = parse_args(["eval", "score", "pairwise", "--answers", "a.json",
                       "--escalate-model", "claude-opus-5-5", *flags])
    assert pairwise_judges(args)[1] == ("claude-opus-5-5", provider)
