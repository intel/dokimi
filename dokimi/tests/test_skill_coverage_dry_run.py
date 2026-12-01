# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval skill-coverage --dry-run`` prices the two calls and builds no client; a cap is still checked.

Part of #94. The preflight cap and its exit code are documented in docs/evaluating-treatments.md:860.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

import dokimi.skill_coverage as sc
from dokimi import cli, llm_pricing
from dokimi.commands import skill_coverage as cmd
from dokimi.defaults import DEFAULT_JUDGE_MODEL, DEFAULT_JUDGE_PROVIDER
from dokimi.novelty import client as client_mod
from dokimi.skill_coverage import _EXTRACT_PROMPT, _EXTRACT_SYSTEM, _MAP_PROMPT, _MAP_SYSTEM, catalogue_text

SKILL_TEXT = "# Skill\nUse the -x flag.\n"


def _cli(monkeypatch, *argv: str) -> int:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    try:
        cli.main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def _skill(tmp_path, text: str = SKILL_TEXT):
    path = tmp_path / "demo" / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _evals(tmp_path):
    path = tmp_path / "evals.json"
    path.write_text(json.dumps({"evals": [
        {"id": "e1", "prompt": "what flag?", "expected_output": "-x"},
        {"id": "e2", "prompt": "default?", "expected_output": "3"},
    ]}), encoding="utf-8")
    return path


@pytest.fixture
def no_client(monkeypatch):
    """Any client construction or model call fails the test: a dry run must make neither."""

    def refuse(*_a, **_k):
        raise AssertionError("a model client was built or called")

    monkeypatch.setattr(cmd, "_client", refuse)
    monkeypatch.setattr(client_mod.LLMClient, "__init__", refuse)
    monkeypatch.setattr(client_mod.LLMClient, "json_object", refuse)
    return refuse


@pytest.fixture
def priced(monkeypatch):
    """List prices come from ``state["price"]`` (None: unpriced); each pricing call is recorded."""
    state: dict[str, Any] = {"price": 0.02, "calls": []}

    def list_cost_usd(model, provider, prompt_tokens, completion_tokens):
        state["calls"].append((model, provider, prompt_tokens, completion_tokens))
        return state["price"]

    monkeypatch.setattr(llm_pricing, "list_cost_usd", list_cost_usd)
    return state


def test_dry_run_builds_no_client_writes_nothing_and_prints_the_estimate(tmp_path, monkeypatch, capsys,
                                                                         no_client, priced):
    out = tmp_path / "coverage.json"
    assert _cli(monkeypatch, "eval", "skill-coverage", str(_skill(tmp_path)), str(_evals(tmp_path)),
                "--out", str(out), "--dry-run") == 0

    text = capsys.readouterr().out
    assert "Estimate: two model calls" in text and "~$0.040000 at list prices" in text
    assert "Dry run: no model was called and nothing was written." in text
    assert not out.exists()
    assert len(priced["calls"]) == 2  # one price per call


def test_dry_run_prices_the_first_call_from_its_exact_prompt(tmp_path, monkeypatch, no_client, priced):
    skill = _skill(tmp_path)
    assert _cli(monkeypatch, "eval", "skill-coverage", str(skill), str(_evals(tmp_path)), "--dry-run") == 0

    model, provider, first_prompt, first_reply = priced["calls"][0]
    exact = len(_EXTRACT_SYSTEM) + len(_EXTRACT_PROMPT.format(skill=SKILL_TEXT))
    assert first_prompt == exact // 4 + 1
    assert first_reply == sc.ESTIMATE_REPLY_TOKENS
    assert (model, provider) == (DEFAULT_JUDGE_MODEL, DEFAULT_JUDGE_PROVIDER)


@pytest.mark.parametrize("skill_text", [SKILL_TEXT, SKILL_TEXT * 2000])
def test_second_call_limits_the_skill_length_used_for_the_requirements(tmp_path, priced, skill_text):
    checks = sc.load_checks(_evals(tmp_path))
    skill = sc.read_skill(_skill(tmp_path, skill_text))
    est = sc.estimate_coverage(skill, checks, "anthropic", "m")
    listing = skill_text[:sc.MAX_REQUIREMENTS * 200]
    mapping = len(_MAP_SYSTEM) + len(_MAP_PROMPT.format(requirements=listing, checks=catalogue_text(checks)))
    assert priced["calls"][1][2] == mapping // 4 + 1
    assert est["calls"] == 2 and est["usd"] == pytest.approx(0.04)


def test_an_unpriced_model_is_estimated_as_unknown_and_exits_0(tmp_path, monkeypatch, capsys, no_client, priced):
    priced["price"] = None
    assert _cli(monkeypatch, "eval", "skill-coverage", str(_skill(tmp_path)), str(_evals(tmp_path)),
                "--dry-run") == 0
    assert "no list price for this model" in capsys.readouterr().out


def test_a_cap_below_the_estimate_is_reported_and_still_exits_0(tmp_path, monkeypatch, capsys, no_client, priced):
    assert _cli(monkeypatch, "eval", "skill-coverage", str(_skill(tmp_path)), str(_evals(tmp_path)),
                "--dry-run", "--max-usd", "0.01") == 0
    text = capsys.readouterr().out
    assert "--max-usd 0.01" in text and "refused before the first call" in text and "exit 3" in text


def test_a_real_run_whose_estimate_is_over_max_usd_is_refused_before_any_client(tmp_path, monkeypatch, capsys,
                                                                                no_client, priced):
    # estimate ~$0.040000 (two calls at $0.02); the cap is $0.01: refused, exit 3, no client built
    assert _cli(monkeypatch, "eval", "skill-coverage", str(_skill(tmp_path)), str(_evals(tmp_path)),
                "--max-usd", "0.01") == 3
    err = capsys.readouterr().err
    assert "--max-usd 0.01" in err and "~$0.040000" in err and "no call was made" in err
    assert "stops it before the first call" in err  # the command makes two calls
    assert "Estimate: two model calls" in err and "prompt + 8000 reply tokens" in err


def test_an_unpriced_model_with_max_usd_is_refused_before_any_client(tmp_path, monkeypatch, capsys, no_client,
                                                                     priced):
    priced["price"] = None
    assert _cli(monkeypatch, "eval", "skill-coverage", str(_skill(tmp_path)), str(_evals(tmp_path)),
                "--max-usd", "5") == 3
    err = capsys.readouterr().err
    assert "no list price" in err and "Estimate: two model calls" in err
    assert "prompt + 8000 reply tokens" in err


@pytest.mark.parametrize("cap", ["1", "0.04"])
def test_a_real_run_whose_estimate_is_within_max_usd_reaches_the_client(tmp_path, monkeypatch, priced, cap):
    built: list[Any] = []

    def record(args):
        built.append(args)
        raise SystemExit(7)

    monkeypatch.setattr(cmd, "_client", record)
    assert _cli(monkeypatch, "eval", "skill-coverage", str(_skill(tmp_path)), str(_evals(tmp_path)),
                "--max-usd", cap) == 7
    assert len(built) == 1


def test_an_input_refusal_is_the_same_under_dry_run_and_exits_2(tmp_path, monkeypatch, no_client, priced):
    assert _cli(monkeypatch, "eval", "skill-coverage", str(tmp_path / "nope.md"), str(_evals(tmp_path)),
                "--dry-run") == 2


def test_an_out_that_would_overwrite_an_input_is_refused_under_dry_run(tmp_path, monkeypatch, no_client, priced):
    evals = _evals(tmp_path)
    assert _cli(monkeypatch, "eval", "skill-coverage", str(_skill(tmp_path)), str(evals),
                "--out", str(evals), "--dry-run") == 2


def test_a_real_run_still_builds_its_client_without_dry_run(tmp_path, monkeypatch, priced):
    built: list[Any] = []

    def record(args):
        built.append(args)
        raise SystemExit(7)  # stop after the client: the point is that a real run reaches it

    monkeypatch.setattr(cmd, "_client", record)
    assert _cli(monkeypatch, "eval", "skill-coverage", str(_skill(tmp_path)), str(_evals(tmp_path))) == 7
    assert len(built) == 1
    assert not priced["calls"]


def test_cap_compares_the_estimate_before_display_rounding(tmp_path, monkeypatch, priced, no_client, capsys):
    priced["price"] = 0.0200002
    assert _cli(monkeypatch, "eval", "skill-coverage", str(_skill(tmp_path)), str(_evals(tmp_path)),
                "--max-usd", "0.04") == 3
    assert "0.0400004" in capsys.readouterr().err


def test_two_decimal_prices_can_add_up_to_the_cap(tmp_path, monkeypatch):
    prices = iter([0.1, 0.2])
    monkeypatch.setattr(llm_pricing, "list_cost_usd", lambda *args: next(prices))
    est = sc.estimate_coverage(sc.read_skill(_skill(tmp_path)), sc.load_checks(_evals(tmp_path)), "anthropic", "m")
    assert cmd._cap_refusal(0.3, est) is None


def test_the_estimate_line_names_the_call_count_the_estimate_returns():
    from dokimi.commands.skill_coverage import _estimate_line

    est = {"calls": 3, "prompt_tokens": 10, "reply_tokens": 12000, "usd": None}
    assert _estimate_line(est).startswith("Estimate: 3 model calls,")
    assert _estimate_line({**est, "calls": 1}).startswith("Estimate: one model call,")
