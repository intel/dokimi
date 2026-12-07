# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval triggers generate --rewrite`: --dry-run prices the rewrite calls and builds no client; --max-usd gates them.

Part of #94 (F1b, spend: paid-guards slice 4, the trigger-set rewrite leaf).
"""

from __future__ import annotations

import json

import pytest

from dokimi import cli, llm, llm_pricing
from dokimi.metrics.usage import UsageRecord

QUESTIONS = ["How do I pin the thread count?", "Why does parallel_for hang?", "Explain task_arena reuse"]


def _cli(monkeypatch, *argv: str) -> int:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    try:
        cli.main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def _catalog(tmp_path):
    root = tmp_path / "skills"
    for name in ("alpha", "beta"):
        (root / name).mkdir(parents=True)
        (root / name / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Does {name} things.\n---\nbody\n", encoding="utf-8")
    return root


def _questions(tmp_path, items=QUESTIONS):
    path = tmp_path / "questions.json"
    path.write_text(json.dumps([{"id": f"q{i}", "question": q} for i, q in enumerate(items, 1)]), encoding="utf-8")
    return path


def _argv(tmp_path, *extra: str, label: str = "none") -> list[str]:
    return ["eval", "triggers", "generate", "--catalog", str(_catalog(tmp_path)),
            "--questions", f"{_questions(tmp_path)}={label}", "--out", str(tmp_path / "set.json"), *extra]


@pytest.fixture
def priced(monkeypatch):
    """Every call's list price is 0.1 USD, whatever the model."""
    monkeypatch.setattr(llm_pricing, "list_cost_usd", lambda *_a, **_k: 0.1)


@pytest.fixture
def no_client(monkeypatch):
    """A model call or a client construction fails the test: a dry run and a refusal must make neither."""

    def refuse(*_a, **_k):
        raise AssertionError("a model client was built or called")

    monkeypatch.setattr(llm, "llm_call_with_usage", refuse)
    monkeypatch.setattr(llm.LLM, "__init__", refuse)
    return refuse


@pytest.fixture
def replies(monkeypatch):
    """The rewrite calls: each returns a first-person text and records the prompt it was given."""
    seen: list[str] = []

    def call(prompt, model, provider="openai", **_k):
        seen.append(prompt)
        return "Please help me with the thing.", UsageRecord(prompt_tokens=10, completion_tokens=5, cost_usd=0.5)

    monkeypatch.setattr(llm, "llm_call_with_usage", call)
    return seen


def test_dry_run_prices_one_rewrite_per_question_and_writes_nothing(tmp_path, monkeypatch, priced, no_client):
    code = _cli(monkeypatch, *_argv(tmp_path, "--rewrite", "--model", "gpt-4o-mini", "--dry-run"))
    assert code == 0
    assert not (tmp_path / "set.json").exists()


def test_dry_run_prints_the_estimate_for_the_rewrite_calls(tmp_path, monkeypatch, priced, no_client, capsys):
    _cli(monkeypatch, *_argv(tmp_path, "--rewrite", "--model", "gpt-4o-mini", "--dry-run"))
    out = capsys.readouterr().out
    assert "Estimate: 3 model calls" in out
    assert "no model was called" in out


def test_dry_run_without_rewrite_calls_no_model_and_writes_nothing(tmp_path, monkeypatch, no_client, capsys):
    assert _cli(monkeypatch, *_argv(tmp_path, "--dry-run")) == 0
    assert not (tmp_path / "set.json").exists()
    assert "no model call" in capsys.readouterr().out


def test_max_usd_refuses_before_the_first_call_when_the_estimate_is_over(tmp_path, monkeypatch, priced, no_client,
                                                                      capsys):
    # 3 calls at 0.1 = 0.3 estimated; a cap of 0.2 is refused before any client exists.
    code = _cli(monkeypatch, *_argv(tmp_path, "--rewrite", "--model", "gpt-4o-mini", "--max-usd", "0.2"))
    assert code == 3
    assert not (tmp_path / "set.json").exists()
    assert "no call was made" in capsys.readouterr().err


def test_max_usd_stops_mid_run_with_exit_1_and_writes_nothing(tmp_path, monkeypatch, priced, replies, capsys):
    # The estimate (0.3) fits the cap (0.6). Each real call costs 0.5: after the first, 0.5 is spent and
    # under 0.6, so the second call goes ahead and brings it to 1.0; the third is refused.
    code = _cli(monkeypatch, *_argv(tmp_path, "--rewrite", "--model", "gpt-4o-mini", "--max-usd", "0.6"))
    assert code == 1
    assert len(replies) == 2
    assert not (tmp_path / "set.json").exists()
    assert "--max-usd cap was reached" in capsys.readouterr().err


def test_max_usd_refusal_hint_names_no_leaf_flag_this_leaf_lacks(tmp_path, monkeypatch, priced, replies, capsys):
    _cli(monkeypatch, *_argv(tmp_path, "--rewrite", "--model", "gpt-4o-mini", "--max-usd", "0.6"))
    err = capsys.readouterr().err
    assert "spend cap reached" in err and "measure less" in err
    assert "--tier" not in err and "--max-atoms" not in err


@pytest.mark.parametrize("gate", [["--dry-run"], ["--max-usd", "5"]])
def test_unknown_expected_skill_is_refused_before_any_rewrite_call(tmp_path, monkeypatch, priced, no_client, capsys,
                                                                   gate):
    code = _cli(monkeypatch, *_argv(tmp_path, "--rewrite", "--model", "gpt-4o-mini", *gate, label="nosuchskill"))
    assert code == 1
    assert not (tmp_path / "set.json").exists()
    assert json.loads(capsys.readouterr().out)["unknown_expected"] == ["nosuchskill"]


def test_max_usd_without_rewrite_is_an_input_error_before_any_call(tmp_path, monkeypatch, no_client, capsys):
    assert _cli(monkeypatch, *_argv(tmp_path, "--max-usd", "1")) == 2
    assert not (tmp_path / "set.json").exists()
    assert "--max-usd needs --rewrite" in capsys.readouterr().err


def test_plain_rewrite_still_writes_the_set(tmp_path, monkeypatch, replies):
    assert _cli(monkeypatch, *_argv(tmp_path, "--rewrite", "--model", "gpt-4o-mini")) == 0
    assert len(replies) == len(QUESTIONS)
    assert all(any(q in p for q in QUESTIONS) for p in replies)  # each prompt carries its question
    data = json.loads((tmp_path / "set.json").read_text(encoding="utf-8"))
    assert data  # written once every rewrite returned
