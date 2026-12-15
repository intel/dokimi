# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`dokimi scan choice` takes `--max-usd` and `--max-calls` (#1997, the paid-leaf contract of #94 J14)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi import cli
from dokimi.artifacts import save_artifact
from dokimi.metrics.usage import UsageRecord
from dokimi.scorecard.choice import Scan
from dokimi.scorecard.web import WebAnswer

MODELS = ["--model", "openai/gpt-4o", "--judge", "anthropic/claude-sonnet-4-5"]  # both have a list price
ANSWER = "Use Example Toolkit. Install the current wheel."
VERDICT = json.dumps({"current": True, "rank": True, "no_retired": True})


@pytest.fixture
def answer_key(tmp_path):
    source = Path(__file__).parent / "fixtures" / "artifacts" / "answer_key.v1.json"
    key = json.loads(source.read_text(encoding="utf-8"))
    key["product"] = "Example Toolkit"
    key["questions"] = [{**row, "answer": "Install the current wheel."} for row in key["questions"]]
    return save_artifact("answer_key", key, tmp_path / "key.json")


@pytest.fixture
def planned_answers(answer_key):
    return sum(len(row["phrasings"]) for row in answer_key["questions"])


def _reply(request):
    return VERDICT if "Grade the candidate" in json.dumps(request.messages) else ANSWER


@pytest.fixture
def priced_calls(fake_llm):
    """Every model call answers, and costs $0.40."""
    fake_llm.usage = UsageRecord(prompt_tokens=10, completion_tokens=5, total_tokens=15, cost_usd=0.4)
    fake_llm.respond = _reply
    return fake_llm


def _scan(monkeypatch, capsys, tmp_path, *extra):
    out = tmp_path / "scan.json"
    monkeypatch.setattr("sys.argv", ["dokimi", "scan", "choice", "--answer-key", str(tmp_path / "key.json"), *MODELS,
                                     "--mode", "training", "--reps", "1", "--out", str(out), "--json", *extra])
    try:
        cli.main()
        code = 0
    except SystemExit as exc:
        code = exc.code
    return code, json.loads(capsys.readouterr().out), out


def test_max_usd_stops_the_scan_and_keeps_the_answers_made(tmp_path, monkeypatch, capsys, answer_key, priced_calls,
                                                           planned_answers):
    code, doc, out = _scan(monkeypatch, capsys, tmp_path, "--max-usd", "1")
    assert code == 3
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert doc["status"] == "budget_stopped"
    assert len(priced_calls.requests) == 3  # answer, judge, answer: $1.20 is past the cap, so the second judge call is refused
    assert saved["partial"]["reason"] == "spend_cap"
    assert (saved["partial"]["answers_done"], saved["partial"]["answers_planned"]) == (1, planned_answers)
    assert [row["status"] for row in saved["answers"]].count("COMPLETE") == 1
    assert len(saved["answers"]) == planned_answers and saved["scores"]["training"]["status"] == "INCONCLUSIVE"
    assert doc["data"] == saved and doc["artifacts"] == {"out": str(out)}
    assert doc["limits"][0]["code"] == "max_usd" and "spend cap reached" in doc["limits"][0]["text"]
    assert (doc["cost"]["cap_usd"], doc["cost"]["spent_usd"], doc["cost"]["calls"]) == (1.0, 1.2, 3)


def test_max_calls_stops_before_the_call_over_the_cap(tmp_path, monkeypatch, capsys, answer_key, priced_calls):
    code, doc, out = _scan(monkeypatch, capsys, tmp_path, "--max-calls", "3")
    assert code == 3
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert len(priced_calls.requests) == 3
    assert saved["partial"]["reason"] == "call_cap" and saved["partial"]["answers_done"] == 1
    assert doc["status"] == "budget_stopped" and doc["limits"][0]["code"] == "max_calls"
    assert doc["cost"]["calls"] == 3 and doc["cost"]["cap_usd"] is None


def test_an_unpriced_call_under_max_usd_stops_the_scan(tmp_path, monkeypatch, capsys, answer_key, fake_llm):
    fake_llm.respond = _reply  # the default usage carries no cost
    code, doc, out = _scan(monkeypatch, capsys, tmp_path, "--max-usd", "1")
    assert code == 3
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert len(fake_llm.requests) == 1
    assert saved["partial"]["reason"] == "no_price" and saved["partial"]["answers_done"] == 0
    assert "--max-calls" in doc["limits"][0]["text"] and doc["limits"][0]["code"] == "max_usd"
    assert doc["cost"]["priced"] is False


def test_without_a_cap_the_scan_is_whole_and_writes_no_partial_block(tmp_path, monkeypatch, capsys, answer_key,
                                                                     priced_calls, planned_answers):
    code, doc, out = _scan(monkeypatch, capsys, tmp_path)
    assert code == 0
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert "partial" not in saved and doc["status"] == "complete"
    assert len(priced_calls.requests) == 2 * planned_answers
    assert doc["cost"]["cap_usd"] is None and doc["limits"] == []


def _web_scan(searches, **caps):
    key = {"product": "Example Toolkit",
           "questions": [{"id": "q", "phrasings": ["How do I install?", "What do I use?"], "answer": "wheel"}]}
    return Scan(key, [("openai", "gpt-4o")], ("anthropic", "claude-sonnet-4-5"), ["web"], 1,
                {"openai": "https://example.org/responses"}, {"openai": "WEB_KEY"}, 1, {}, **caps)


@pytest.fixture
def searches(monkeypatch):
    made = []

    def search(prompt, model, endpoint, key_env):
        made.append(prompt)
        return WebAnswer("COMPLETE", answer=ANSWER, calls=1)

    monkeypatch.setattr("dokimi.scorecard.choice.responses_search", search)
    return made


def test_web_answers_count_against_max_calls(searches, fake_llm):
    fake_llm.respond = _reply
    data, spend = _web_scan(searches, max_calls=2).run_with_spend()
    assert len(searches) == 1 and len(fake_llm.requests) == 1  # search, judge: the second search is refused
    assert data["partial"]["reason"] == "call_cap" and data["partial"]["answers_done"] == 1
    assert spend.calls == 2


def test_a_web_call_has_no_price_so_max_usd_stops_the_scan_at_it(searches, fake_llm):
    fake_llm.respond = _reply
    data, spend = _web_scan(searches, max_usd=5.0).run_with_spend()
    assert len(searches) == 1 and fake_llm.requests == []  # the paid search is kept out of grading: its price is unknown
    assert data["partial"]["reason"] == "no_price" and data["partial"]["answers_done"] == 0
    assert (spend.calls, spend.unpriced_calls) == (1, 1)


def test_dry_run_with_a_cap_prices_the_plan_and_calls_nothing(tmp_path, monkeypatch, capsys, answer_key, fake_llm,
                                                              planned_answers):
    code, doc, out = _scan(monkeypatch, capsys, tmp_path, "--max-usd", "5", "--dry-run")
    assert code == 0 and fake_llm.requests == [] and not out.exists()
    assert doc["cost"]["cap_usd"] == 5.0 and doc["data"]["planned_calls"]["training_answers"] == planned_answers
    assert 0 < doc["data"]["estimate"]["usd"] < 5 and doc["data"]["refusal"] is None


def test_dry_run_without_a_cap_keeps_its_document(tmp_path, monkeypatch, capsys, answer_key, fake_llm, planned_answers):
    code, doc, _ = _scan(monkeypatch, capsys, tmp_path, "--dry-run")
    assert code == 0 and doc["cost"]["cap_usd"] is None
    assert doc["data"] == {"planned_calls": {"training_answers": planned_answers, "web_answers": 0,
                                             "judge_calls_at_most": planned_answers}}


def test_a_cap_below_the_estimate_is_refused_before_any_call(tmp_path, monkeypatch, capsys, answer_key, fake_llm):
    code, doc, out = _scan(monkeypatch, capsys, tmp_path, "--max-usd", "0.0001")
    assert code == 3 and fake_llm.requests == [] and not out.exists()
    assert doc["status"] == "budget_stopped" and "exceeds the cap" in doc["limits"][0]["text"]


def test_a_web_scan_under_max_usd_is_refused_before_any_call(tmp_path, monkeypatch, capsys, answer_key, fake_llm):
    code, doc, _ = _scan(monkeypatch, capsys, tmp_path, "--max-usd", "5", "--mode", "web",
                         "--web-route", "openai=https://example.org/responses", "--web-key-env", "WEB_KEY")
    assert code == 3 and fake_llm.requests == []
    assert "web-search answers" in doc["limits"][0]["text"] and "--max-calls" in doc["limits"][0]["text"]


def test_max_usd_is_refused_on_a_cli_provider_before_any_call(tmp_path, monkeypatch, capsys, answer_key, fake_llm):
    out = tmp_path / "scan.json"
    monkeypatch.setattr("sys.argv", ["dokimi", "scan", "choice", "--answer-key", str(tmp_path / "key.json"),
                                     "--model", "claude-cli/sonnet", "--judge", "anthropic/claude-sonnet-4-5",
                                     "--max-usd", "1", "--out", str(out), "--json"])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    doc = json.loads(capsys.readouterr().out)
    assert stop.value.code == 2 and "claude-cli" in doc["error"]["message"] and "--max-calls" in doc["error"]["message"]
    assert fake_llm.requests == [] and not out.exists()


@pytest.mark.parametrize("flag", [["--max-usd", "0"], ["--max-usd", "-1"], ["--max-usd", "nan"], ["--max-calls", "0"]])
def test_a_cap_that_is_not_positive_is_a_usage_error(tmp_path, monkeypatch, capsys, answer_key, fake_llm, flag):
    monkeypatch.setattr("sys.argv", ["dokimi", "scan", "choice", "--answer-key", str(tmp_path / "key.json"), *MODELS, *flag])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    assert stop.value.code == 2 and fake_llm.requests == []


def test_a_stopped_scan_is_not_a_finished_one_for_scan_review(tmp_path, monkeypatch, capsys, answer_key, priced_calls):
    _, _, out = _scan(monkeypatch, capsys, tmp_path, "--max-calls", "3")
    notes = tmp_path / "notes.json"
    notes.write_text("{}", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["dokimi", "scan", "review", str(out), "--notes", str(notes), "--json"])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    assert stop.value.code == 2 and "partial choice_scan artifact" in json.loads(capsys.readouterr().out)["error"]["message"]
