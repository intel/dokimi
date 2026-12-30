# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`dokimi scan choice` takes `--max-usd` and `--max-calls` (#1997, the paid-leaf contract of #94 J14)."""

from __future__ import annotations

import itertools
import json
from pathlib import Path

import litellm
import pytest

from dokimi import cli
from dokimi.artifacts import save_artifact
from dokimi.llm import Reply
from dokimi.llm_pricing import list_cost_usd
from dokimi.metrics.usage import UsageRecord
from dokimi.scorecard.choice import (
    ANSWER_REPLY_TOKENS,
    ANSWER_REPLY_TOKENS_HIGH,
    JUDGE_REPLY_TOKENS,
    JUDGE_REPLY_TOKENS_HIGH,
    STOPPED_REASON,
    UNGRADED_REASON,
    RunCap,
    Scan,
)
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
    assert (saved["partial"]["answers_done"], saved["partial"]["answers_planned"]) == (2, planned_answers)
    assert [row["status"] for row in saved["answers"]].count("COMPLETE") == 1
    ungraded = saved["answers"][1]  # the second answer was paid for: it stays, ungraded
    assert (ungraded["status"], ungraded["answer"]) == ("INCONCLUSIVE", ANSWER) and ungraded["reason"] == UNGRADED_REASON
    assert set(ungraded["checks"].values()) == {None}
    assert len(saved["answers"]) == planned_answers and saved["scores"]["training"]["status"] == "INCONCLUSIVE"
    assert doc["data"] == saved and doc["artifacts"] == {"out": str(out)}
    assert doc["limits"][0]["code"] == "max_usd" and "spend cap reached" in doc["limits"][0]["text"]
    assert (doc["cost"]["cap_usd"], doc["cost"]["spent_usd"], doc["cost"]["calls"]) == (1.0, 1.2, 3)


def test_max_calls_stops_before_the_call_over_the_cap(tmp_path, monkeypatch, capsys, answer_key, priced_calls):
    code, doc, out = _scan(monkeypatch, capsys, tmp_path, "--max-calls", "3")
    assert code == 3
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert len(priced_calls.requests) == 3
    assert saved["partial"]["reason"] == "call_cap" and saved["partial"]["answers_done"] == 2
    assert doc["status"] == "budget_stopped" and doc["limits"][0]["code"] == "max_calls"
    assert doc["cost"]["calls"] == 3 and doc["cost"]["cap_usd"] is None


def test_an_unpriced_call_under_max_usd_stops_the_scan(tmp_path, monkeypatch, capsys, answer_key, fake_llm):
    fake_llm.respond = _reply  # the default usage carries no cost
    code, doc, out = _scan(monkeypatch, capsys, tmp_path, "--max-usd", "1")
    assert code == 3
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert len(fake_llm.requests) == 1
    assert saved["partial"]["reason"] == "no_price" and saved["partial"]["answers_done"] == 1
    assert (saved["answers"][0]["status"], saved["answers"][0]["answer"]) == ("INCONCLUSIVE", ANSWER)  # the paid reply is kept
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
    monkeypatch.setenv("WEB_KEY", "test-web-credential")

    def search(prompt, model, endpoint, key_env):
        made.append(prompt)
        return WebAnswer("COMPLETE", answer=ANSWER, calls=1, citations=["https://example.org/page"],
                         search_results=["https://example.org/page"], search_result_ranks=[1])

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
    assert data["partial"]["reason"] == "no_price" and data["partial"]["answers_done"] == 1
    kept = data["answers"][0]  # the answer and its web evidence stay as an ungraded row
    assert (kept["status"], kept["answer"], kept["citations"]) == ("INCONCLUSIVE", ANSWER, ["https://example.org/page"])
    assert kept["search_results"] == ["https://example.org/page"]
    assert data["answers"][1]["reason"] == STOPPED_REASON
    assert (spend.calls, spend.unpriced_calls) == (1, 1)


def test_a_missing_web_credential_takes_no_call_slot(monkeypatch, fake_llm):
    monkeypatch.delenv("WEB_KEY", raising=False)
    fake_llm.respond = _reply
    key = {"product": "Example Toolkit", "questions": [{"id": "q", "phrasings": ["How do I install?"], "answer": "wheel"}]}
    scan = Scan(key, [("openai", "gpt-4o")], ("anthropic", "claude-sonnet-4-5"), ["training", "web"], 1,
                {"openai": "https://example.org/responses"}, {"openai": "WEB_KEY"}, 1, {}, max_calls=2)
    data, _ = scan.run_with_spend()
    assert "partial" not in data  # the training answer and its judge used both slots; no web request was due
    assert data["answers"][1]["reason"] == "missing web route credential in WEB_KEY"


def test_a_timed_out_attempt_is_an_unpriced_call_that_stops_a_max_usd_scan(fake_llm):
    # litellm's Timeout carries status_code 408: a 4xx, but the provider may have billed the request
    fake_llm.push(litellm.Timeout("read timed out", model="gpt-4o", llm_provider="openai"))
    fake_llm.respond = _reply
    key = {"product": "Example Toolkit", "questions": [{"id": "q", "phrasings": ["How?", "Why?"], "answer": "wheel"}]}
    scan = Scan(key, [("openai", "gpt-4o")], ("anthropic", "claude-sonnet-4-5"), ["training"], 1, {}, {}, 1, {}, max_usd=5.0)
    data, spend = scan.run_with_spend()
    assert len(fake_llm.requests) == 1  # no retry and no second cell: the timed-out request may have been paid for
    assert data["partial"]["reason"] == "no_price" and data["partial"]["answers_done"] == 0
    assert (spend.calls, spend.unpriced_calls) == (1, 1)


@pytest.mark.parametrize(("name", "status", "requests", "statuses"), [
    ("RateLimitError", 429, 5, ["COMPLETE", "COMPLETE"]),  # retried: the failed attempt, then two answers and two judge calls
    ("AuthenticationError", 401, 3, ["INCONCLUSIVE", "COMPLETE"]),  # not retried: the first answer fails, the second goes on
])
def test_a_4xx_reply_was_not_billed_so_it_is_no_unpriced_call_under_max_usd(priced_calls, name, status, requests, statuses):
    priced_calls.push(type(name, (Exception,), {"status_code": status})(f"{name}: {status}"))
    key = {"product": "Example Toolkit", "questions": [{"id": "q", "phrasings": ["How?", "Why?"], "answer": "wheel"}]}
    scan = Scan(key, [("openai", "gpt-4o")], ("anthropic", "claude-sonnet-4-5"), ["training"], 1, {}, {}, 1, {}, max_usd=5.0)
    data, spend = scan.run_with_spend()
    assert "partial" not in data and [row["status"] for row in data["answers"]] == statuses
    assert len(priced_calls.requests) == requests and spend.unpriced_calls == 0
    assert spend.calls == requests and spend.priced_calls == spend.calls  # the refused attempt is a counted call at $0
    assert spend.spent_usd == pytest.approx(0.4 * (requests - 1))


def test_a_rate_limited_first_request_is_counted_when_max_calls_refuses_its_retry(priced_calls):
    priced_calls.push(type("RateLimitError", (Exception,), {"status_code": 429})("RateLimitError: 429"))
    key = {"product": "Example Toolkit", "questions": [{"id": "q", "phrasings": ["How?"], "answer": "wheel"}]}
    scan = Scan(key, [("openai", "gpt-4o")], ("anthropic", "claude-sonnet-4-5"), ["training"], 1, {}, {}, 1, {}, max_calls=1)
    data, spend = scan.run_with_spend()
    assert data["partial"]["reason"] == "call_cap" and len(priced_calls.requests) == 1
    assert (spend.calls, spend.unpriced_calls, spend.spent_usd) == (1, 0, 0.0)


def test_a_5xx_reply_may_have_been_billed_so_it_is_an_unpriced_call_under_max_usd(priced_calls):
    priced_calls.push(type("InternalServerError", (Exception,), {"status_code": 500})("InternalServerError: 500"))
    key = {"product": "Example Toolkit", "questions": [{"id": "q", "phrasings": ["How?", "Why?"], "answer": "wheel"}]}
    scan = Scan(key, [("openai", "gpt-4o")], ("anthropic", "claude-sonnet-4-5"), ["training"], 1, {}, {}, 1, {}, max_usd=5.0)
    data, spend = scan.run_with_spend()
    assert len(priced_calls.requests) == 1 and data["partial"]["reason"] == "no_price"
    assert spend.unpriced_calls == 1


def test_a_billed_reply_without_choices_is_counted_in_the_shared_spend(priced_calls):
    from types import SimpleNamespace

    from dokimi.llm import Reply

    fake_llm = priced_calls
    fake_llm.push(Reply(text=None, usage=fake_llm.usage, response=SimpleNamespace(choices=[])))  # billed, then LLM.complete raises
    key = {"product": "Example Toolkit", "questions": [{"id": "q", "phrasings": ["How?", "Why?"], "answer": "wheel"}]}
    scan = Scan(key, [("openai", "gpt-4o")], ("anthropic", "claude-sonnet-4-5"), ["training"], 1, {}, {}, 1, {}, max_usd=0.5)
    data, spend = scan.run_with_spend()
    assert len(fake_llm.requests) == 2  # the empty reply, then the second answer: $0.80 is past the cap, so its judge is refused
    assert (spend.calls, spend.spent_usd) == (2, 0.8) and data["answers"][0]["status"] == "INCONCLUSIVE"
    assert data["partial"]["reason"] == "spend_cap"  # unrecorded, the first reply left $0.40 spent and the judge went on


def test_answers_done_counts_the_answers_kept_not_the_rows_a_cap_did_not_stop(fake_llm, monkeypatch):
    monkeypatch.delenv("WEB_KEY", raising=False)
    fake_llm.respond = _reply
    key = {"product": "Example Toolkit", "questions": [{"id": "q", "phrasings": ["How?"], "answer": "wheel"}]}
    scan = Scan(key, [("openai", "gpt-4o")], ("anthropic", "claude-sonnet-4-5"), ["web", "training"], 1,
                {"openai": "https://example.org/responses"}, {"openai": "WEB_KEY"}, 1, {}, max_calls=1)
    data, _ = scan.run_with_spend()
    assert [row["status"] for row in data["answers"]] == ["INCONCLUSIVE", "INCONCLUSIVE"]
    assert [("answer" in row) for row in data["answers"]] == [False, True]  # no web credential: nothing was asked
    assert (data["partial"]["answers_done"], data["partial"]["answers_planned"]) == (1, 2)


@pytest.mark.parametrize(("max_calls", "done", "graded"), [(16, 8, 8), (19, 10, 9)])  # NOT RUN rows; one ungraded row
def test_a_stop_after_more_than_seventy_percent_is_still_no_choice_value(fake_llm, max_calls, done, graded):
    fake_llm.respond = _reply
    key = {"product": "Example Toolkit", "questions": [{"id": "q", "component": "c", "answer": "wheel",
                                                         "phrasings": [f"How {n}?" for n in range(10)]}]}
    scan = Scan(key, [("openai", "gpt-4o")], ("anthropic", "claude-sonnet-4-5"), ["training"], 1, {}, {}, 1, {},
                max_calls=max_calls)
    data, _ = scan.run_with_spend()
    assert data["partial"]["answers_done"] == done  # coverage is 0.8 or 0.9, past the 0.7 rule
    for summary in (data["scores"]["training"], data["components"]["c"]["training"]):
        assert (summary["status"], summary["choice"], summary["answers"]) == ("INCONCLUSIVE", None, graded)


def test_a_scan_that_does_not_reach_a_cap_keeps_its_choice_value(fake_llm):
    fake_llm.respond = _reply
    key = {"product": "Example Toolkit", "questions": [{"id": "q", "answer": "wheel", "phrasings": ["How?", "Why?"]}]}
    scan = Scan(key, [("openai", "gpt-4o")], ("anthropic", "claude-sonnet-4-5"), ["training"], 1, {}, {}, 1, {}, max_calls=4)
    data, _ = scan.run_with_spend()
    assert "partial" not in data and data["scores"]["training"]["status"] == "COMPLETE"
    assert data["scores"]["training"]["choice"] == 10.0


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


def _scan_text(monkeypatch, capsys, tmp_path, *extra, mode="training"):
    monkeypatch.setattr("sys.argv", ["dokimi", "scan", "choice", "--answer-key", str(tmp_path / "key.json"), *MODELS,
                                     "--mode", mode, "--reps", "1", *extra])
    try:
        cli.main()
        code = 0
    except SystemExit as exc:
        code = exc.code
    return code, capsys.readouterr()


def test_a_stopped_scan_says_so_for_a_person(tmp_path, monkeypatch, capsys, answer_key, priced_calls, planned_answers):
    code, text = _scan_text(monkeypatch, capsys, tmp_path, "--max-calls", "3", "--out", str(tmp_path / "scan.json"))
    assert code == 3 and "training Choice INCONCLUSIVE" in text.out
    assert (f"Stopped: call cap reached: 3 of 3 calls made (next call: claude-sonnet-4-5). Raise --max-calls, or measure less; "
            f"2 of {planned_answers} answers were made and are in {tmp_path / 'scan.json'}") in text.err


def test_a_refused_scan_says_why_for_a_person(tmp_path, monkeypatch, capsys, answer_key, fake_llm):
    code, text = _scan_text(monkeypatch, capsys, tmp_path, "--max-usd", "0.0001")
    assert code == 3 and fake_llm.requests == []
    assert "exceeds the cap" in text.err and text.err.rstrip().endswith("no call was made")


def test_dry_run_with_a_cap_says_what_a_real_run_would_do_for_a_person(tmp_path, monkeypatch, capsys, answer_key):
    code, within = _scan_text(monkeypatch, capsys, tmp_path, "--max-usd", "5", "--dry-run")
    assert code == 0
    assert "Estimate: ~$" in within.out and "Real run: within --max-usd 5" in within.out
    code, over = _scan_text(monkeypatch, capsys, tmp_path, "--max-usd", "0.0001", "--dry-run")
    assert code == 0 and "Real run: refused before the first call (exit 3): " in over.out and "exceeds the cap" in over.out
    _, web = _scan_text(monkeypatch, capsys, tmp_path, "--max-usd", "5", "--dry-run", "--web-route",
                           "openai=https://example.org/responses", "--web-key-env", "WEB_KEY", mode="web")
    assert "Estimate: no list price for every planned call" in web.out and "web-search answers" in web.out
    _, plain = _scan_text(monkeypatch, capsys, tmp_path, "--dry-run")
    assert plain.out.startswith("Planned calls before retries:") and "Estimate" not in plain.out


def test_a_stopped_scan_is_not_a_finished_one_for_scan_review(tmp_path, monkeypatch, capsys, answer_key, priced_calls):
    _, _, out = _scan(monkeypatch, capsys, tmp_path, "--max-calls", "3")
    notes = tmp_path / "notes.json"
    notes.write_text("{}", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["dokimi", "scan", "review", str(out), "--notes", str(notes), "--json"])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    assert stop.value.code == 2 and "partial choice_scan artifact" in json.loads(capsys.readouterr().out)["error"]["message"]


@pytest.mark.parametrize(("reason", "advice"), [
    ("spend_cap", "Rerun with a higher --max-usd, or without the cap"),
    ("call_cap", "Rerun with a higher --max-calls, or without the cap"),
    ("no_price", "Drop --max-usd to run unmetered"),
])
def test_the_refusal_of_a_partial_scan_gives_the_advice_for_its_reason(tmp_path, reason, advice):
    from dokimi.artifacts import load_artifact
    from dokimi.files import InputError

    path = tmp_path / "scan.json"
    path.write_text(json.dumps({"partial": {"reason": reason, "message": "m"}}), encoding="utf-8")
    with pytest.raises(InputError) as refused:
        load_artifact("choice_scan", path, validate=False)
    assert str(refused.value).endswith(advice)


def _billed(fake_llm, *answer_tokens, judge_tokens=JUDGE_REPLY_TOKENS):
    """Each call is billed at list price for what it was sent and what came back, at four characters a token.

    The answers take the given lengths in turn.
    """
    lengths = itertools.cycle(answer_tokens)

    def respond(request):
        sent = "\n".join(message["content"] for message in request.messages)
        judging = "Grade the candidate" in sent
        reply_tokens = judge_tokens if judging else next(lengths)
        prompt_tokens = len(sent) // 4 + 1
        usage = UsageRecord(prompt_tokens=prompt_tokens, completion_tokens=reply_tokens,
                            total_tokens=prompt_tokens + reply_tokens, model=request.model, provider=request.provider,
                            cost_usd=list_cost_usd(request.model, request.provider, prompt_tokens, reply_tokens))
        return Reply(text=VERDICT if judging else "x" * (4 * reply_tokens), usage=usage, finish_reason="stop")

    fake_llm.respond = respond


def _estimate(monkeypatch, capsys, tmp_path, *extra):
    """``data`` of a priced dry run: the estimate and the refusal."""
    code, text = _scan_text(monkeypatch, capsys, tmp_path, "--max-usd", "1000", "--dry-run", "--json", *extra)
    assert code == 0
    return json.loads(text.out)["data"]


@pytest.mark.parametrize(("answer_tokens", "judge_tokens", "figure"), [
    (ANSWER_REPLY_TOKENS, JUDGE_REPLY_TOKENS, "usd"),
    (ANSWER_REPLY_TOKENS_HIGH, JUDGE_REPLY_TOKENS_HIGH, "usd_high"),
])
def test_a_run_whose_replies_have_the_assumed_length_costs_the_figure(tmp_path, monkeypatch, capsys, answer_key, fake_llm,
                                                                      answer_tokens, judge_tokens, figure):
    estimate = _estimate(monkeypatch, capsys, tmp_path)["estimate"]
    _billed(fake_llm, answer_tokens, judge_tokens=judge_tokens)
    _, doc, _ = _scan(monkeypatch, capsys, tmp_path)
    assert doc["cost"]["spent_usd"] == pytest.approx(estimate[figure], abs=2e-6)
    assert (estimate["assumed_answer_tokens"], estimate["assumed_answer_tokens_high"]) == (400, 2000)
    assert (estimate["assumed_judge_tokens"], estimate["assumed_judge_tokens_high"]) == (30, 500)
    assert estimate["usd"] < estimate["usd_high"] == round(estimate["usd_high"], 6)
    assert set(estimate) == {"usd", "usd_high", "web_answers_unpriced", "assumed_answer_tokens",
                             "assumed_answer_tokens_high", "assumed_judge_tokens", "assumed_judge_tokens_high"}


def test_replies_shorter_than_assumed_cost_less_than_the_low_figure(tmp_path, monkeypatch, capsys, answer_key, fake_llm):
    estimate = _estimate(monkeypatch, capsys, tmp_path)["estimate"]
    _billed(fake_llm, 20, 100)
    code, doc, _ = _scan(monkeypatch, capsys, tmp_path, "--max-usd", str(estimate["usd"]))
    assert code == 0 and doc["cost"]["spent_usd"] < estimate["usd"]


def test_longer_replies_pass_the_low_figure_and_stop_a_run_capped_between_the_two(
        tmp_path, monkeypatch, capsys, answer_key, fake_llm, planned_answers):
    estimate = _estimate(monkeypatch, capsys, tmp_path)["estimate"]
    cap = round(estimate["usd"] * 1.5, 6)
    _billed(fake_llm, 3 * ANSWER_REPLY_TOKENS, ANSWER_REPLY_TOKENS, 2 * ANSWER_REPLY_TOKENS)
    code, text = _scan_text(monkeypatch, capsys, tmp_path, "--max-usd", str(cap), "--json")
    doc = json.loads(text.out)  # stdout holds the one document; the warning is on stderr
    assert code == 3 and doc["status"] == "budget_stopped" and "Warning" not in text.out
    assert "may stop part of the way through" in text.err and f"--max-usd {cap:g}" in text.err
    assert f"~${estimate['usd']:.6f}" in text.err and f"~${estimate['usd_high']:.6f}" in text.err
    assert doc["data"]["partial"]["answers_done"] < planned_answers
    assert estimate["usd"] < doc["cost"]["spent_usd"] < estimate["usd_high"]


@pytest.mark.parametrize(("end", "offset", "outcome"), [
    ("usd", -1e-6, "refused"),
    ("usd", 0, "may stop"),
    ("usd", 1e-6, "may stop"),
    ("usd_high", -1e-6, "may stop"),
    ("usd_high", 0, "within"),
    ("usd_high", 1e-6, "within"),
])
def test_the_cap_is_held_to_both_figures_before_the_first_call(tmp_path, monkeypatch, capsys, answer_key, fake_llm,
                                                              end, offset, outcome):
    estimate = _estimate(monkeypatch, capsys, tmp_path)["estimate"]
    cap = f"{estimate[end] + offset:.6f}"
    figures = (f"~${estimate['usd']:.6f} at list prices for answers of 400 tokens (judge reply 30), "
               f"~${estimate['usd_high']:.6f} for answers of 2000 tokens (judge reply 500)")
    lines = {"refused": "Real run: refused before the first call (exit 3): ",
             "may stop": "Real run: starts, but may stop mid-run: ", "within": "Real run: within --max-usd "}

    code, dry = _scan_text(monkeypatch, capsys, tmp_path, "--max-usd", cap, "--dry-run")
    assert code == 0 and f"Estimate: {figures}" in dry.out and "depends on the length of the answers" in dry.out
    assert lines[outcome] in dry.out and dry.out.count("Real run:") == 1 and dry.err == ""
    assert fake_llm.requests == []

    _billed(fake_llm, 20)
    code, real = _scan_text(monkeypatch, capsys, tmp_path, "--max-usd", cap)
    assert (code, bool(fake_llm.requests)) == ((3, False) if outcome == "refused" else (0, True))
    assert ("may stop part of the way through" in real.err) is (outcome == "may stop")
    assert (figures in real.err) is (outcome != "within")
    assert ("exceeds the cap" in real.err) is (outcome == "refused")


@pytest.mark.parametrize("extra", [
    ["--model", "openai/no-such-model-for-prices"],
    ["--mode", "web", "--web-route", "openai=https://example.org/responses", "--web-key-env", "WEB_KEY"],
])
def test_a_scan_with_no_price_has_neither_figure(tmp_path, monkeypatch, capsys, answer_key, fake_llm, extra):
    data = _estimate(monkeypatch, capsys, tmp_path, *extra)
    assert data["estimate"]["usd"] is None and data["estimate"]["usd_high"] is None and data["refusal"]
    _, text = _scan_text(monkeypatch, capsys, tmp_path, "--max-usd", "5", "--dry-run", *extra)
    assert "Estimate: no list price for every planned call" in text.out and "~$" not in text.out
    assert "may stop" not in text.out + text.err and fake_llm.requests == []


def _agrees_with_totals(cost):
    rows = cost["by_role"]
    assert sum(row["calls"] for row in rows) == cost["calls"]
    assert sum(row["spent_usd"] for row in rows) == pytest.approx(cost["spent_usd"], abs=2e-6)
    assert all(row["priced"] for row in rows) is cost["priced"]
    return {row["role"]: row for row in rows}


def test_the_cost_block_splits_a_stopped_run_by_role(tmp_path, monkeypatch, capsys, answer_key, fake_llm):
    cap = round(_estimate(monkeypatch, capsys, tmp_path)["estimate"]["usd"] * 1.5, 6)
    _billed(fake_llm, 1200, 400, 800, judge_tokens=70)
    code, doc, _ = _scan(monkeypatch, capsys, tmp_path, "--max-usd", str(cap))
    assert code == 3 and doc["status"] == "budget_stopped"
    roles = _agrees_with_totals(doc["cost"])  # the call that passed the cap is in its role's row
    judged = [r for r in fake_llm.requests if "Grade the candidate" in r.messages[0]["content"]]
    answered = len(fake_llm.requests) - len(judged)
    assert (roles["choice-answer"]["calls"], roles["choice-judge"]["calls"]) == (answered, len(judged))
    assert roles["choice-judge"]["completion_tokens"] == 70 * len(judged)
    assert roles["choice-answer"]["completion_tokens"] == sum(itertools.islice(itertools.cycle((1200, 400, 800)), answered))
    assert roles["choice-answer"]["prompt_tokens"] == sum(
        len(r.messages[-1]["content"]) // 4 + 1 for r in fake_llm.requests if r not in judged)


def test_several_answering_models_share_one_row(tmp_path, monkeypatch, capsys, answer_key, priced_calls, planned_answers):
    _, doc, _ = _scan(monkeypatch, capsys, tmp_path, "--model", "openai/gpt-4o-mini")
    roles = _agrees_with_totals(doc["cost"])
    assert [row["role"] for row in doc["cost"]["by_role"]] == ["choice-answer", "choice-judge"]
    assert roles["choice-answer"]["calls"] == roles["choice-judge"]["calls"] == 2 * planned_answers
    assert (roles["choice-answer"]["prompt_tokens"], roles["choice-answer"]["completion_tokens"]) == (
        20 * planned_answers, 10 * planned_answers)


def _two_questions(**caps):
    key = {"product": "Example Toolkit", "questions": [{"id": "q", "phrasings": ["How?", "Why?"], "answer": "wheel"}]}
    return Scan(key, [("openai", "gpt-4o")], ("anthropic", "claude-sonnet-4-5"), ["training"], 1, {}, {}, 1, {}, **caps)


@pytest.mark.parametrize(("name", "status", "priced", "calls"), [
    ("RateLimitError", 429, True, {"choice-answer": 3, "choice-judge": 2}),  # the refused attempt is a call at $0
    ("InternalServerError", 500, False, {"choice-answer": 1}),  # it may have been billed, and it stops the run
])
def test_a_failed_attempt_is_counted_in_its_role(priced_calls, name, status, priced, calls):
    priced_calls.push(type(name, (Exception,), {"status_code": status})(f"{name}: {status}"))
    _, spend = _two_questions(max_usd=5.0).run_with_spend()
    rows = spend.by_role()
    assert {row["role"]: row["calls"] for row in rows} == calls and rows[0]["priced"] is priced
    assert sum(row["calls"] for row in rows) == spend.calls
    assert sum(row["spent_usd"] for row in rows) == pytest.approx(spend.spent_usd)


def test_a_failed_attempt_reports_no_token_count(priced_calls):
    priced_calls.push(type("RateLimitError", (Exception,), {"status_code": 429})("RateLimitError: 429"))
    _, spend = _two_questions(max_calls=1).run_with_spend()
    assert spend.by_role() == [{"role": "choice-answer", "calls": 1, "spent_usd": 0.0, "priced": True,
                                "prompt_tokens": None, "completion_tokens": None}]


def test_a_billed_reply_without_choices_is_counted_in_its_role(priced_calls):
    from types import SimpleNamespace

    priced_calls.push(Reply(text=None, usage=priced_calls.usage, response=SimpleNamespace(choices=[])))
    _, spend = _two_questions().run_with_spend()
    roles = {row["role"]: row for row in spend.by_role()}
    assert (roles["choice-answer"]["calls"], roles["choice-judge"]["calls"]) == (2, 1)
    assert sum(row["spent_usd"] for row in roles.values()) == pytest.approx(spend.spent_usd) == pytest.approx(1.2)


def test_a_replayed_reply_is_a_call_at_no_cost_with_no_token_count(fake_llm):
    fake_llm.usage = UsageRecord(prompt_tokens=10, completion_tokens=5, cost_usd=0.4, replayed=True)
    fake_llm.respond = _reply
    _, spend = _two_questions(max_calls=4).run_with_spend()
    assert spend.by_role() == [
        {"role": role, "calls": 2, "spent_usd": 0.0, "priced": True, "prompt_tokens": None, "completion_tokens": None}
        for role in ("choice-answer", "choice-judge")]


@pytest.mark.parametrize(("sent", "shown"), [
    ((10, 0), (20, 0)),  # an empty completion
    ((0, 7), (0, 14)),
    ((0, 0), (None, None)),  # what a reply with no usage reads as
])
def test_a_zero_beside_a_reported_token_count_is_a_count(fake_llm, sent, shown):
    fake_llm.usage = UsageRecord(prompt_tokens=sent[0], completion_tokens=sent[1], cost_usd=0.001)
    fake_llm.respond = _reply
    _, spend = _two_questions().run_with_spend()
    assert [(row["prompt_tokens"], row["completion_tokens"]) for row in spend.by_role()] == [shown, shown]


def test_a_web_search_is_counted_as_an_answering_call(searches, fake_llm):
    fake_llm.respond = _reply
    _, spend = _web_scan(searches).run_with_spend()
    answered, judged = spend.by_role()
    assert (answered["role"], answered["calls"], answered["priced"], answered["prompt_tokens"]) == (
        "choice-answer", 2, False, None)
    assert (judged["role"], judged["calls"]) == ("choice-judge", 2)


def test_a_role_row_is_rounded_to_six_places(fake_llm):
    fake_llm.usage = UsageRecord(prompt_tokens=10, completion_tokens=5, cost_usd=0.1234567)
    fake_llm.respond = _reply
    _, spend = _two_questions().run_with_spend()
    assert [row["spent_usd"] for row in spend.by_role()] == [0.246913, 0.246913]


def test_a_role_gives_back_the_call_slot_of_a_replayed_reply_as_the_cap_does():
    cap = RunCap(None, max_calls=1, measure_less="measure less")
    share = cap.shares["choice-answer"]
    share.before_call("m")
    share.record(UsageRecord(replayed=True), "m")
    share.before_call("m")  # the slot is free again
    assert cap.started_calls == 1


def test_a_web_only_scan_with_no_route_prices_no_call():
    key = {"product": "Example Toolkit", "questions": [{"id": "q", "phrasings": ["How?"], "answer": "wheel"}]}
    scan = Scan(key, [("openai", "gpt-4o")], ("anthropic", "claude-sonnet-4-5"), ["web"], 1, {}, {}, 1, {})
    assert (scan.priced_estimate()["usd"], scan.priced_estimate()["usd_high"]) == (0.0, 0.0)


def test_the_help_names_the_assumed_answer_lengths(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["dokimi", "scan", "choice", "--help"])
    with pytest.raises(SystemExit):
        cli.main()
    shown = " ".join(capsys.readouterr().out.split())
    assert f"for answers of {ANSWER_REPLY_TOKENS} and of {ANSWER_REPLY_TOKENS_HIGH} tokens" in shown
    assert "not a bound" in shown
