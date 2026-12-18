# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import pytest

from dokimi.cli import parse_args


@pytest.mark.parametrize(("argv", "option", "first", "last", "dests"), [
    (["eval", "score", "pointwise", "--answers", "a.json", "--product", "p"],
     "--judge", "openai/gpt-4o", "claude-sonnet-5-5", ("judge_model", "judge_provider", "judge_provider_named")),
    (["eval", "score", "pairwise", "--answers", "a.json"],
     "--judge", "openai/gpt-4o", "claude-sonnet-5-5", ("judge_model", "judge_provider", "judge_provider_named")),
    (["benchmark", "run", "--library", "onetbb"],
     "--model", "anthropic/claude-opus-5-5", "claude-haiku-5-5", ("model", "provider")),
    (["tools", "preference", "--groups", "groups.json"],
     "--model", "anthropic/claude-haiku-5-5", "gpt-6.1-sol", ("model", "provider")),
    (["content", "novelty", "analyze", "--artifact", "skill:s"],
     "--model", "anthropic/claude-haiku-5-5", "gpt-4o", ("model", "provider")),
    (["content", "novelty", "analyze", "--artifact", "skill:s"],
     "--extract-model", "openai/gpt-4o", "claude-haiku-5-5", ("extract_model", "extract_provider")),
])
def test_a_later_bare_reference_uses_the_leaf_defaults(argv, option, first, last, dests):
    only = parse_args([*argv, option, last])
    repeated = parse_args([*argv, option, first, option, last])
    assert tuple(getattr(repeated, dest) for dest in dests) == tuple(getattr(only, dest) for dest in dests)


@pytest.mark.parametrize(("argv", "option", "ref", "message"), [
    (["answers", "generate", "--product", "p", "--questions", "q.json"],
     "--model", "google/gemini-2.5-pro", "`google` is not a provider for this command"),
    (["tools", "preference", "--groups", "groups.json"],
     "--model", "claude-cli/", "`claude-cli` is not a provider for this command"),
    (["tools", "preference", "--groups", "groups.json"],
     "--model", "openai/ ", "--model openai/ has no model"),
    (["eval", "score", "pointwise", "--answers", "a.json", "--product", "p"],
     "--judge", "openai/ ", "--judge openai/ has no model"),
    (["content", "novelty", "analyze", "--artifact", "skill:s"],
     "--extract-model", "anthropic/", "--extract-model anthropic/ has no model"),
    (["content", "novelty", "probe", "--artifact", "skill:s", "--atoms", "atoms.json"],
     "--extract-model", "openai/ ", "--extract-model openai/ has no model"),
    (["catalog", "novelty", "catalog", "--out-dir", "out/sweep"],
     "--extract-model", "openai/", "--extract-model openai/ has no model"),
])
def test_malformed_qualified_references_fail_at_parse(argv, option, ref, message, capsys):
    with pytest.raises(SystemExit) as exc:
        parse_args([*argv, option, ref])
    assert exc.value.code == 2
    assert message in capsys.readouterr().err


@pytest.mark.parametrize(("ref", "model", "provider"), [
    ("google/gemini-2.5-pro", "gemini-2.5-pro", "google"),
    ("gemini/gemini-2.5-pro", "gemini-2.5-pro", "gemini"),
    ("vertex_ai/gemini-2.5-pro", "gemini-2.5-pro", "vertex_ai"),
    ("groq/llama-3.3-70b-versatile", "groq/llama-3.3-70b-versatile", "openai"),
    ("meta-llama/llama", "meta-llama/llama", "openai"),
])
def test_trigger_rewrites_recognize_legacy_providers_and_keep_bare_names(ref, model, provider):
    args = parse_args(["eval", "triggers", "generate", "--catalog", "c", "--out", "o.json",
                       "--rewrite", "--model", ref])
    assert (args.model, args.provider) == (model, provider)


@pytest.mark.parametrize(("adapter", "model", "provider", "fixture"), [
    (["--model", "claude-cli/sonnet"], "sonnet", "claude-cli", False),
    (["--model", "gpt-4o"], "gpt-4o", "openai", False),
    (["--fixture"], None, "openai", True),
])
def test_delivery_scan_keeps_its_adapter_choices(adapter, model, provider, fixture):
    args = parse_args(["delivery", "scan", "--manifest", "m.json", "--tasks", "t.json",
                       "--corpus", "c.json", "--out", "out.json", *adapter])
    assert (args.model, args.provider, args.fixture) == (model, provider, fixture)


@pytest.mark.parametrize(("ref", "model", "provider", "warning"), [
    ("anthropic/claude-haiku-4", "claude-haiku-4", "anthropic", True),
    ("openrouter/anthropic/claude-haiku-4", "anthropic/claude-haiku-4", "openrouter", False),
])
@pytest.mark.parametrize("judge_args", [
    ["--judge-provider", "openrouter", "--judge-model", "anthropic/claude-sonnet-4"],
    ["--judge", "openrouter/anthropic/claude-sonnet-4"],
])
def test_openrouter_judge_warns_about_an_ambiguous_extractor_ref(ref, model, provider, warning, judge_args, capsys):
    from dokimi.novelty.cost import role_models

    args = parse_args(["content", "novelty", "analyze", "--artifact", "skill:x",
                       *judge_args, "--extract-model", ref])
    assert role_models(args)["extractor"] == (model, provider)
    stderr = capsys.readouterr().err
    if warning:
        assert "selects anthropic" in stderr
        assert "--extract-model openrouter/anthropic/claude-haiku-4" in stderr
    else:
        assert "--extract-model" not in stderr


def test_skill_sensitivity_requires_a_model_and_keeps_its_named_provider(capsys):
    argv = ["skill", "sensitivity", "skill:s", "--queries", "q.json"]
    with pytest.raises(SystemExit) as exc:
        parse_args(argv)
    assert exc.value.code == 2
    assert "required: --model" in capsys.readouterr().err
    args = parse_args([*argv, "--model", "amazon-bedrock/claude-haiku-5-5"])
    assert (args.model, args.provider) == ("claude-haiku-5-5", "amazon-bedrock")


@pytest.mark.parametrize("reverse", [False, True])
def test_only_the_first_panel_judge_controls_the_extractor_warning(reverse, capsys):
    judges = ["anthropic/claude-sonnet-4", "openrouter/anthropic/claude-sonnet-4"]
    if reverse:
        judges.reverse()
    parse_args(["content", "novelty", "analyze", "--artifact", "skill:x", "--judge", judges[0],
                "--judge", judges[1], "--extract-model", "anthropic/claude-haiku-4"])
    assert ("selects anthropic" in capsys.readouterr().err) == reverse
