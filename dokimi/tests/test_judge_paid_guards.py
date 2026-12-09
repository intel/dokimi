# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval score pointwise`, `eval judge validate|wording`: --dry-run prices the judge calls and builds no judge;
--max-usd refuses an over-cap plan before its first call.

Part of #94 (F1b, spend: paid-guards slice 5, the three judge leaves).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from dokimi import cli
from dokimi.eval.judge import Judge
from dokimi.eval.judge_plan import price_plan

LONG = "Use parallel_for to split the loop across the worker threads, then join them. " * 30


def _cli(monkeypatch, *argv: str) -> int:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    try:
        cli.main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


@pytest.fixture
def no_judge(monkeypatch):
    """Building a judge (and with it a model client) fails the test: a dry run and a refusal must build none."""

    def refuse(*_a, **_k):
        raise AssertionError("a judge or model client was built")

    monkeypatch.setattr(Judge, "__init__", refuse)


def _answers_file(tmp_path, n: int = 3):
    """Answers in the `with_docs` / `without_docs` shape `eval score pointwise` reads."""
    path = tmp_path / "answers.json"
    rows = [
        {"question_id": f"Q{i}", "question_text": f"How do I split loop {i}?",
         "with_docs": {"answer": LONG + str(i), "retrieved_docs": [{"snippet": "parallel_for"}]},
         "without_docs": {"answer": LONG + "no docs " + str(i)}}
        for i in range(n)
    ]
    path.write_text(json.dumps(rows), encoding="utf-8")
    return str(path)


def _arms_file(tmp_path, n: int = 3):
    """Answers in the `arms` shape `eval judge validate|wording` read (degradation pairs are built from them)."""
    path = tmp_path / "arms.json"
    rows = [
        {"question_id": f"Q{i}", "question_text": f"How do I split loop {i}?",
         "arms": {"baseline": {"answer": LONG + str(i)}, "skill": {"answer": LONG + "more " + str(i)}}}
        for i in range(n)
    ]
    path.write_text(json.dumps(rows), encoding="utf-8")
    return str(path)


def test_pointwise_dry_run_count_matches_the_real_run(provider_calls, tmp_path, monkeypatch, capsys):
    answers = _answers_file(tmp_path, 2)
    out = tmp_path / "eval.json"
    argv = ["eval", "score", "pointwise", "--product", "lib", "--answers", answers, "--out", str(out),
            "--judge", "openai/gpt-x"]
    assert _cli(monkeypatch, *argv, "--dry-run") == 0
    dry = capsys.readouterr().out
    assert provider_calls.calls == []  # the dry run made no call
    assert not out.exists()  # and wrote nothing
    assert "eval score pointwise, openai/gpt-x: 4 judge calls" in dry
    assert _cli(monkeypatch, *argv) == 0
    assert len(provider_calls.calls) == 4  # the real run makes the calls the plan priced


def test_pointwise_over_cap_is_refused_before_the_first_call(provider_calls, no_judge, tmp_path, monkeypatch, capsys):
    argv = ["eval", "score", "pointwise", "--product", "lib", "--answers", _answers_file(tmp_path, 2),
            "--judge", "openai/gpt-x", "--max-usd", "0.000000001", "--out", str(tmp_path / "eval.json")]
    assert _cli(monkeypatch, *argv) == 3
    assert provider_calls.calls == []
    assert "no call was made" in capsys.readouterr().err
    assert not (tmp_path / "eval.json").exists()


def test_validate_dry_run_builds_no_judge(provider_calls, no_judge, tmp_path, monkeypatch, capsys):
    argv = ["eval", "judge", "validate", "--answers", _arms_file(tmp_path), "--product", "lib",
            "--judge", "openai/gpt-x", "--bases", "2", "--dry-run"]
    assert _cli(monkeypatch, *argv) == 0
    assert "eval judge validate, openai/gpt-x: 2 base answers x" in capsys.readouterr().out
    assert provider_calls.calls == []


def test_validate_over_cap_is_refused_exit_3(provider_calls, no_judge, tmp_path, monkeypatch, capsys):
    argv = ["eval", "judge", "validate", "--answers", _arms_file(tmp_path), "--product", "lib",
            "--judge", "openai/gpt-x", "--bases", "2", "--max-usd", "0.000000001"]
    assert _cli(monkeypatch, *argv) == 3
    assert provider_calls.calls == []


def test_validate_pairwise_is_not_priced(tmp_path, monkeypatch, capsys):
    argv = ["eval", "judge", "validate", "--answers", _arms_file(tmp_path), "--mode", "pairwise", "--dry-run"]
    assert _cli(monkeypatch, *argv) == 2
    assert "do not price --mode pairwise" in capsys.readouterr().err


def test_validate_typed_scorer_dry_run_makes_no_model_call(no_judge, tmp_path, monkeypatch, capsys):
    argv = ["eval", "judge", "validate", "--answers", _arms_file(tmp_path), "--scorer", "typed:laya",
            "--dry-run"]
    assert _cli(monkeypatch, *argv) == 0
    assert "0 model calls" in capsys.readouterr().out


@pytest.mark.parametrize(("extra", "message"), [
    (["--scorer", "foo"], "unknown --scorer"),
    (["--scorer", "typed:foo"], "unknown typed scorer backend"),
    (["--scorer", "typed:laya", "--context", "stored"], "the typed scorer does not"),
])
@pytest.mark.parametrize("dry_run", [[], ["--dry-run"]])
def test_validate_refuses_bad_scorer_arguments_before_loading_a_scorer(
    no_judge, tmp_path, monkeypatch, capsys, extra, message, dry_run,
):
    argv = ["eval", "judge", "validate", "--answers", _arms_file(tmp_path)]
    assert _cli(monkeypatch, *argv, *extra, *dry_run) == 2
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("sampling", [["--bases", "10"], ["--sequential", "--max-bases", "10"]])
def test_validate_dry_run_refuses_an_unpaired_arm_with_stored_material(
    no_judge, tmp_path, monkeypatch, capsys, sampling,
):
    from dokimi.digest import digest_text

    material = "Use parallel_for."
    empty, skill = digest_text(""), digest_text(material)
    answers = Path(_arms_file(tmp_path))
    rows = json.loads(answers.read_text(encoding="utf-8"))
    for row in rows:
        baseline = row["arms"]["baseline"]
        baseline.update(answer=baseline["answer"] + "\n```python\nprint(1)\n```\n", judge_context_sha256=empty)
        row["arms"]["skill"]["judge_context_sha256"] = skill
    answers.write_text(json.dumps({"answers": rows, "judge_materials": {empty: "", skill: material}}),
                       encoding="utf-8")
    argv = ["eval", "judge", "validate", "--answers", str(answers), "--context", "stored",
            "--variants", "strip_code", "--dry-run", *sampling]
    assert _cli(monkeypatch, *argv) == 2
    err = capsys.readouterr().err
    assert "Arm(s) ['skill']" in err
    assert sampling[-2] in err


def test_wording_dry_run_counts_every_condition_and_builds_no_judge(provider_calls, no_judge, tmp_path,
                                                                   monkeypatch, capsys):
    argv = ["eval", "judge", "wording", "--answers", _arms_file(tmp_path), "--product", "lib",
            "--judge", "openai/gpt-x", "--bases", "2", "--redraws", "1", "--wordings", "persona",
            "--judge-temperature", "0", "--dry-run"]
    assert _cli(monkeypatch, *argv) == 0
    out = capsys.readouterr().out
    assert "x 3 conditions" in out  # the original, one re-draw, one rewording
    assert "judge calls" in out
    assert provider_calls.calls == []


def test_wording_over_cap_is_refused_exit_3(provider_calls, no_judge, tmp_path, monkeypatch):
    argv = ["eval", "judge", "wording", "--answers", _arms_file(tmp_path), "--product", "lib",
            "--judge", "openai/gpt-x", "--bases", "2", "--wordings", "persona", "--judge-temperature", "0",
            "--max-usd", "0.000000001"]
    assert _cli(monkeypatch, *argv) == 3
    assert provider_calls.calls == []


@pytest.mark.parametrize("leaf", ["pointwise", "validate"])
@pytest.mark.parametrize("option", [["--dry-run"], ["--max-usd", "0.000000001"]])
def test_judge_plan_rejects_unsupported_sampling(provider_calls, no_judge, tmp_path, monkeypatch, capsys, leaf, option):
    command, answers = (["score", "pointwise"], _answers_file(tmp_path)) if leaf == "pointwise" else (
        ["judge", "validate"], _arms_file(tmp_path))
    assert _cli(monkeypatch, "eval", *command, "--product", "lib", "--answers", answers,
                "--judge", "claude-cli/sonnet", "--judge-temperature", "0.2", *option) == 2
    assert "claude-cli takes no temperature or seed" in capsys.readouterr().err
    assert provider_calls.calls == []


def test_validate_dry_run_warns_about_self_judging(provider_calls, no_judge, tmp_path, monkeypatch, capsys):
    path = Path(_arms_file(tmp_path))
    rows = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({"model": "gpt-x", "provider": "openai", "answers": rows}), encoding="utf-8")
    assert _cli(monkeypatch, "eval", "judge", "validate", "--answers", str(path), "--product", "lib",
                "--judge", "openai/gpt-x", "--dry-run") == 0
    assert "answer model equals judge model" in capsys.readouterr().err
    assert provider_calls.calls == []


def test_price_plan_plain_run_is_not_priced_and_goes_on(capsys):
    assert price_plan(["x" * 10], label="l", model="gpt-x", provider="openai", dry_run=False, max_usd=None) is None
    assert capsys.readouterr().out == ""


def test_price_plan_dry_run_stops_with_exit_0_and_says_nothing_was_called(capsys):
    assert price_plan(["x" * 10], label="l", model="gpt-x", provider="openai", dry_run=True, max_usd=None) == 0
    assert "no model was called" in capsys.readouterr().out


def test_price_plan_refusal_returns_exit_3_and_never_exits(capsys):
    code = price_plan(["x" * 10], label="l", model="gpt-x", provider="openai", dry_run=False, max_usd=1e-12)
    assert code == 3
    assert "no call was made" in capsys.readouterr().err


def _planned_calls(out: str) -> int:
    match = re.search(r"(\d+) judge calls", out)
    assert match, out
    return int(match.group(1))


def test_validate_dry_run_count_matches_the_real_run(provider_calls, tmp_path, monkeypatch, capsys):
    from dokimi.eval.degrade import DEGRADATIONS

    argv = ["eval", "judge", "validate", "--answers", _arms_file(tmp_path), "--product", "lib",
            "--judge", "openai/gpt-x", "--bases", "2", "--variants", next(iter(DEGRADATIONS)), "--seed", "1"]
    assert _cli(monkeypatch, *argv, "--dry-run") == 0
    planned = _planned_calls(capsys.readouterr().out)
    assert provider_calls.calls == []
    _cli(monkeypatch, *argv)  # the verdict may be FAIL (exit 1); the calls are what is compared
    assert planned > 0 and len(provider_calls.calls) == planned


@pytest.mark.parametrize(("redraws", "temperature"), [("-1", []), ("0", ["--judge-temperature", "0"])])
def test_wording_dry_run_count_matches_the_real_run(provider_calls, tmp_path, monkeypatch, capsys, redraws, temperature):
    from dokimi.eval.degrade import DEGRADATIONS
    from tests import provider_calls as fake

    # A reworded prompt is not one the fake knows by its first line; every purpose gets the judge reply here.
    monkeypatch.setattr(fake, "canned_reply", lambda _purpose: fake.JUDGE_REPLY)

    argv = ["eval", "judge", "wording", "--answers", _arms_file(tmp_path), "--product", "lib",
            "--judge", "openai/gpt-x", "--bases", "2", "--variants", next(iter(DEGRADATIONS)), "--seed", "1",
            "--redraws", redraws, "--wordings", "persona", *temperature]
    assert _cli(monkeypatch, *argv, "--dry-run") == 0
    planned = _planned_calls(capsys.readouterr().out)
    assert provider_calls.calls == []
    assert _cli(monkeypatch, *argv) == 0
    assert planned > 0 and len(provider_calls.calls) == planned
