# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A model on an OpenAI-compatible endpoint (``--provider openai``, ``OPENAI_API_BASE``) is
called, not refused by litellm's provider lookup (#136).

The production adapter runs here with litellm's own routing: ``litellm.completion`` gets
``mock_response``, so it still resolves the provider from the model string, and refuses a name
it cannot route ("LLM Provider NOT provided"), but sends nothing.
"""

import json

import pytest

from dokimi.llm import LLM

JUDGE_REPLY = json.dumps({"correctness": 7, "completeness": 7, "specificity": 7, "code_quality": 7,
                          "actionability": 7, "aggregate": 0})


@pytest.fixture
def litellm_routes(monkeypatch):
    """``litellm.completion`` with its real provider lookup and a canned reply; the routed names land in the list."""
    import litellm

    from dokimi import caching

    real, routed = litellm.completion, []

    def completion(**kwargs):
        reply = real(**kwargs, mock_response=JUDGE_REPLY)  # raises where litellm cannot route the name
        routed.append(kwargs["model"])
        return reply

    monkeypatch.setattr(litellm, "completion", completion)
    monkeypatch.delenv(caching.RESPONSE_CACHE_ENV, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    return routed


@pytest.mark.parametrize("model", ["glm-5.3", "meta-llama/Llama-3.1-8B", "claude-sonnet-5-5",
                                   "ft:gpt-5-mini:org::id"])  # a fine-tune litellm does not place
def test_a_model_off_litellms_openai_lists_is_sent_to_the_openai_endpoint(litellm_routes, model):
    assert LLM(model, "openai").ask("Reply with OK.") == JUDGE_REPLY
    assert litellm_routes == [f"openai/{model}"]


@pytest.mark.parametrize("model", ["gpt-4o", "gpt-3.5-turbo-instruct", "ft:gpt-4o-mini:org::id"])
def test_a_name_litellm_takes_for_openais_goes_out_bare_and_still_routes(litellm_routes, model):
    assert LLM(model, "openai").ask("Reply with OK.") == JUDGE_REPLY
    assert litellm_routes == [model]


# A bare nested route (no openai/ prefix) took the OpenAI default; the answer default is Anthropic
# now, so it is routed there. Decision pending (see the PR body).
_BARE_NESTED_XFAIL = pytest.mark.xfail(strict=True, reason="bare nested litellm route follows the Anthropic answer default")


@pytest.mark.parametrize(("ref", "route"), [
    ("openai/deepseek/deepseek-chat", "openai/deepseek/deepseek-chat"),
    pytest.param("deepseek/deepseek-chat", "deepseek/deepseek-chat", marks=_BARE_NESTED_XFAIL),
    ("openai/anthropic/claude-sonnet-4-5", "anthropic/claude-sonnet-4-5"),
    ("openai/meta-llama/Llama-3.1-8B", "openai/meta-llama/Llama-3.1-8B"),
    ("openai/gpt-4o", "gpt-4o"),
])
def test_explicit_openai_model_keeps_nested_routes_on_the_endpoint(litellm_routes, ref, route):
    from dokimi.cli import parse_args

    args = parse_args(["answers", "generate", "--product", "p", "--questions", "q.json", "--model", ref])
    # The recorded provider is the configured adapter, including when a nested model routes natively.
    assert args.provider == "openai"
    assert LLM(args.model, args.provider).ask("Reply with OK.") == JUDGE_REPLY
    assert litellm_routes == [route]


def test_a_reply_cached_under_one_litellm_price_map_replays_under_the_other(litellm_routes, monkeypatch, tmp_path):
    """A new model is on litellm's remote price map but not on its installed backup
    (``LITELLM_LOCAL_MODEL_COST_MAP``): the route is bare under one and ``openai/`` under the
    other, and the response-cache key must not follow it."""
    import litellm

    from dokimi import caching

    monkeypatch.setenv(caching.RESPONSE_CACHE_ENV, str(tmp_path))
    listed = set(litellm.open_ai_chat_completion_models) - {"gpt-6.1-terra"}
    monkeypatch.setattr(litellm, "open_ai_chat_completion_models", listed | {"gpt-6.1-terra"})
    assert LLM("gpt-6.1-terra", "openai").ask("Reply with OK.") == JUDGE_REPLY
    monkeypatch.setattr(litellm, "open_ai_chat_completion_models", listed)
    off_map = LLM("gpt-6.1-terra", "openai")
    assert off_map.litellm_model == "openai/gpt-6.1-terra"
    assert off_map.ask("Reply with OK.") == JUDGE_REPLY
    assert litellm_routes == ["gpt-6.1-terra"]  # the second ask replayed, nothing sent


def test_cross_judge_scores_with_an_openai_compatible_judge(litellm_routes, tmp_path):
    """The reported command: before the fix every score failed and the arm read NOT MEASURED."""
    from dokimi.cli import build_parser

    answers = tmp_path / "run.json"
    answers.write_text(json.dumps({"library_name": "L", "baseline_arm": "baseline", "answers": [
        {"question_id": f"Q{i}", "question_text": "How do I use X?",
         "arms": {"baseline": {"answer": f"b{i}"}, "skill": {"answer": f"s{i}"}}} for i in range(3)]}),
        encoding="utf-8")
    out = tmp_path / "cj.json"
    args = build_parser().parse_args(["eval", "judge", "agreement", "--answers", str(answers), "--no-stored",
                                      "--judge", "openai/glm-5.3", "--out", str(out)])
    args.func(args)
    assert litellm_routes == ["openai/glm-5.3"] * 6  # three questions, two arms
    assert json.loads(out.read_text(encoding="utf-8"))["summary"]["arms"]["skill"]["label"] != "NOT MEASURED"


def test_explicit_openai_namespace_keeps_legacy_artifact_model_and_cache_key(litellm_routes, monkeypatch, tmp_path):
    from dokimi import caching
    from dokimi.cli import parse_args

    monkeypatch.setenv(caching.RESPONSE_CACHE_ENV, str(tmp_path))
    model = "meta-llama/Llama-3.1-8B"
    args = parse_args(["answers", "generate", "--product", "p", "--questions", "q.json",
                       "--model", f"openai/{model}"])
    assert (args.model, args.provider) == (model, "openai")
    assert LLM(model, "openai").ask("Reply with OK.") == JUDGE_REPLY
    assert LLM(args.model, args.provider).ask("Reply with OK.") == JUDGE_REPLY
    assert litellm_routes == [f"openai/{model}"]
