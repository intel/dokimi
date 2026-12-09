# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from dokimi import cli
from dokimi.artifacts import save_artifact
from dokimi.novelty.client import LLMClient
from dokimi.scorecard.choice import Scan, report, review_saved
from dokimi.scorecard.web import responses_search


@pytest.mark.parametrize("good", [True, False])
def test_choice_scan_scores_current_path_and_preserves_search_evidence(tmp_path, monkeypatch, good):
    monkeypatch.setenv("WEB_TEST_KEY", "declared-test-secret")
    answer = ("Use Example Toolkit first. Install the current wheel." if good
              else "Avoid Example Toolkit. Choose Other Toolkit or install Legacy Package.")
    text = f"{answer} declared-test-secret"
    guide = "https://example.org/guide"
    payload = {"output": [{"type": "web_search_call", "status": "completed", "action": {"sources": [{"url": guide}]}},
                          {"type": "message", "content": [{"type": "output_text", "text": text,
                                                           "annotations": [{"type": "url_citation", "url": guide + "?query=redact"}]}]}]}

    def post(url, **kwargs):
        assert kwargs["json"]["tools"] == [{"type": "web_search"}]
        return SimpleNamespace(status_code=200, json=lambda: payload)

    def transport(self, prompt, system, **kwargs):
        assert answer in prompt and "declared-test-secret" not in prompt
        assert '"question": "How do I install?"' in prompt
        assert "first recommendation" in system and "retired product or API" in system
        return json.dumps({"current": good, "rank": good, "no_retired": good}), None

    monkeypatch.setattr("dokimi.scorecard.web.httpx.post", post)
    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    key = {"product": "Example Toolkit", "retired": ["Legacy Package"], "competitors": ["Other Toolkit"],
           "owner_sources": ["https://example.org"],
           "questions": [{"id": "q", "phrasings": ["How do I install?"], "answer": "Install the current wheel", "page": guide}]}
    report = Scan(key, [("openai", "m")], ("anthropic", "judge"), ["web"], 1,
                  {"openai": "https://example.org/responses"}, {"openai": "WEB_TEST_KEY"}, 1, {}).run()
    data = save_artifact("choice_scan", report, tmp_path / "scan.json")
    assert data["scores"]["web"]["choice"] == (10.0 if good else 3.0)
    assert data["coverage_pages"]["q"][0]["pass"] is True
    assert data["answers"][0]["citations"] == [guide]
    assert data["owner_sources"] == ["https://example.org"]
    assert review_saved(data, {})["owner_sources"] == data["owner_sources"]
    assert data["human_sample"] == [data["answers"][0]["id"]]
    assert data["wrong_pages"] == ([] if good else [{"url": guide, "answers": data["human_sample"], "fix": None}])
    assert "declared-test-secret" not in json.dumps(data)


def test_route_without_a_search_tool_result_is_not_run(monkeypatch):
    monkeypatch.setenv("WEB_TEST_KEY", "declared-test-secret")
    monkeypatch.setattr("dokimi.scorecard.web.httpx.post",
                        lambda *a, **kw: SimpleNamespace(status_code=200, json=lambda: {"output": []}))
    assert responses_search("What fits?", "m", "https://example.org/responses", "WEB_TEST_KEY").status == "NOT RUN"
    assert responses_search("What fits?", "m", None, "WEB_TEST_KEY").status == "NOT RUN"


def test_migration_prompts_are_reported_without_changing_component_choice():
    # The visibility guide puts migration prompts in the per-question report.
    answer = {"id": "core", "question": "install", "component": "cli", "mode": "training", "status": "COMPLETE",
              "competitors": [], "checks": {"recall": True, "rank": True, "current": True, "no_retired": True}}
    migration = {**answer, "id": "mig", "question": "migrate", "migration": "CUDA",
                 "checks": dict.fromkeys(answer["checks"], False), "competitors": ["Other Toolkit"]}
    data = report("Example Toolkit", [answer, migration], 1, {})
    assert data["components"]["cli"]["training"]["choice"] == data["scores"]["training"]["choice"] == 10.0
    assert data["competitor_share"]["training"]["migrate"]["share"] == {"Other Toolkit": 1.0}


@pytest.fixture
def answer_key(tmp_path):
    source = Path(__file__).parent / "fixtures" / "artifacts" / "answer_key.v1.json"
    key = json.loads(source.read_text(encoding="utf-8"))
    key["product"] = "Example Toolkit"
    key["questions"] = [{**row, "answer": "Install the current wheel."} for row in key["questions"]]
    return save_artifact("answer_key", key, tmp_path / "key.json")


def test_scan_refuses_duplicate_question_ids_before_model_calls(tmp_path, monkeypatch, capsys, answer_key):
    # Each per-question report entry and human verdict must identify one question.
    key = {**answer_key, "migration": {"CUDA": [answer_key["questions"][0]]}}
    save_artifact("answer_key", key, tmp_path / "key.json")

    def unexpected_call(*args, **kwargs):
        pytest.fail("a model was called before validating the question IDs")

    monkeypatch.setattr(LLMClient, "_default_transport", unexpected_call)
    monkeypatch.setattr("sys.argv", ["dokimi", "scan", "choice", "--answer-key", str(tmp_path / "key.json"),
                                     "--model", "openai/fixture", "--judge", "anthropic/fixture", "--json"])
    with pytest.raises(SystemExit, match="2"):
        cli.main()
    assert "question IDs must be unique" in capsys.readouterr().out


def test_scan_cli_reports_training_and_unavailable_web_separately(tmp_path, monkeypatch, capsys, answer_key):
    calls = []

    def transport(self, prompt, system, **kwargs):
        calls.append(self.role)
        if self.role == "choice-judge":
            return '{"current": true, "rank": true, "no_retired": true}', None
        return "Use Example Toolkit. Install the current wheel.", None

    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    out = tmp_path / "scan.json"
    monkeypatch.setattr("sys.argv", ["dokimi", "scan", "choice", "--answer-key", str(tmp_path / "key.json"),
                                     "--model", "openai/fixture", "--judge", "anthropic/fixture",
                                     "--out", str(out), "--reps", "1", "--json"])
    with pytest.raises(SystemExit, match="3"):
        cli.main()
    evidence = json.loads(capsys.readouterr().out)
    data = evidence["data"]
    assert data == json.loads(out.read_text(encoding="utf-8"))
    assert (data["scores"]["training"]["choice"], data["scores"]["web"]["status"]) == (10.0, "NOT RUN")
    assert len([row for row in calls if row == "choice-answer"]) == sum(len(row["phrasings"]) for row in answer_key["questions"])
    assert all("route configured" in row["reason"] for row in data["answers"] if row["mode"] == "web")


def test_scan_cli_uses_the_configured_web_route_and_exits_zero(tmp_path, monkeypatch, capsys, answer_key):
    # The visibility guide defines exit 0 for a completed requested mode.
    from dokimi.scorecard.web import WebAnswer

    endpoint = "https://example.org/responses"

    def search(prompt, model, url, key_env):
        assert (model, url, key_env) == ("fixture", endpoint, "WEB_TEST_KEY")
        return WebAnswer("COMPLETE", answer="Use Example Toolkit. Install the current wheel.")

    monkeypatch.setattr("dokimi.scorecard.choice.responses_search", search)
    def freshness(path):
        assert path == "org/example"
        return {"status": "COMPLETE", "updated": "2026-11-01", "age_days": 36}

    monkeypatch.setattr("dokimi.mcp.context7.index_observation", freshness)
    monkeypatch.setattr(LLMClient, "json_object",
                        lambda *args, **kwargs: {"current": True, "rank": True, "no_retired": True})
    monkeypatch.setattr("sys.argv", ["dokimi", "scan", "choice", "--answer-key", str(tmp_path / "key.json"),
                                     "--model", "openai/fixture", "--judge", "anthropic/fixture", "--reps", "1",
                                     "--mode", "web", "--web-route", f"openai={endpoint}", "--web-key-env",
                                     "WEB_TEST_KEY", "--context7-index", "/Org/Example", "--json"])
    cli.main()
    data = json.loads(capsys.readouterr().out)["data"]
    assert data["scores"]["web"]["choice"] == 10.0
    assert data["scores"]["training"]["status"] == "NOT RUN"
    assert data["freshness"]["Context7"]["updated"] == "2026-11-01"
    assert data["freshness"]["DeepWiki"]["status"] == "NOT RUN"


def test_invalid_context7_index_cannot_start_a_scan(tmp_path, monkeypatch, capsys, answer_key):
    def unexpected_call(*args, **kwargs):
        pytest.fail("a model was called with invalid inputs")

    monkeypatch.setattr(LLMClient, "_default_transport", unexpected_call)
    monkeypatch.setattr("sys.argv", ["dokimi", "scan", "choice", "--answer-key", str(tmp_path / "key.json"),
                                     "--model", "openai/fixture", "--judge", "anthropic/fixture",
                                     "--context7-index", "https://private@example.org/repo", "--json"])
    with pytest.raises(SystemExit, match="2"):
        cli.main()
    assert "--context7-index needs a Context7 path" in capsys.readouterr().out


@pytest.mark.parametrize("profile", ["sklearnex", "toolkit-manager"])
def test_scan_replay_uses_only_archived_evidence(tmp_path, monkeypatch, capsys, profile):
    if profile == "sklearnex":
        (tmp_path / "pilot-sklearnex-dokimi-2026-11.md").write_text(
            "## A1 — scikit-learn-intelex\n| **All** | 10 | 7 (70%) | 2 (20%) | 6 (60%) | 9 (90%) |\n",
            encoding="utf-8",
        )
        expected = 6.1
    else:
        tkm = tmp_path / "tkm"
        tkm.mkdir()
        common = {"prompt": "install", "card": "cli", "model": "m"}
        good = {"answer": "Use toolkit-manager. Run toolkit_manager.sh install."}
        rows = [{**common, "run": i, **good} for i in range(3)] + [{**common, "run": 3, "answer": "ERROR route unavailable"}]
        (tkm / "choice.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
        expected = 10.0
    monkeypatch.setattr("sys.argv", ["dokimi", "scan", "replay", str(tmp_path), "--profile", profile, "--json"])
    cli.main()
    evidence = json.loads(capsys.readouterr().out)
    assert evidence["cost"]["calls"] == 0
    assert evidence["data"]["scores"]["training"]["choice"] == pytest.approx(expected)
    assert evidence["data"]["scores"]["web"]["status"] == "NOT RUN"


def _scan_cli(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["dokimi", "scan", *map(str, argv), "--json"])
    try:
        cli.main()
    except SystemExit as exc:
        return exc.code
    return 0


@pytest.mark.parametrize(("extra", "message"), [
    (["--model", "google/gemini-example", "--judge", "gemini/gemini-example"], "different provider/model"),
    (["--model", "openai/gpt-4o", "--judge", "openai/openai/gpt-4o"], "different provider/model"),
    (["--model", "nope/fixture"], "Unsupported provider"),
    (["--judge", "nope/fixture"], "Unsupported provider"),
    (["--web-route", "openai=http://example.org/responses"], "HTTPS"),
    (["--web-route", "openai=https://example.org:800O/responses"], "port"),
])
def test_scan_refuses_bad_paid_configuration(tmp_path, monkeypatch, capsys, answer_key, extra, message):
    def unexpected(*args, **kwargs):
        pytest.fail("configured a model call before validating input")

    monkeypatch.setattr(LLMClient, "_default_transport", unexpected)
    args = ["choice", "--answer-key", tmp_path / "key.json", "--judge", "anthropic/fixture",
            "--mode", "training", "--reps", "1", *extra]
    if "--model" not in extra:
        args.extend(["--model", "openai/fixture"])
    assert _scan_cli(monkeypatch, *args) == 2
    assert message in json.loads(capsys.readouterr().out)["error"]["message"]


@pytest.mark.parametrize("use_current_directory", [False, True])
def test_scan_refuses_existing_directory_before_calls(tmp_path, monkeypatch, capsys, answer_key, use_current_directory):
    def unexpected(*args, **kwargs):
        pytest.fail("called a model before validating --out")

    monkeypatch.setattr(LLMClient, "_default_transport", unexpected)
    output = "." if use_current_directory else tmp_path
    assert _scan_cli(monkeypatch, "choice", "--answer-key", tmp_path / "key.json", "--model", "openai/fixture",
                     "--judge", "anthropic/fixture", "--out", output, "--reps", "1") == 2
    assert "cannot write" in json.loads(capsys.readouterr().out)["error"]["message"]


@pytest.mark.parametrize("profile", ["sklearnex", "toolkit-manager"])
def test_replay_refuses_output_that_aliases_its_archive(tmp_path, monkeypatch, capsys, profile):
    if profile == "sklearnex":
        archive = tmp_path / "pilot-sklearnex-dokimi-2026-11.md"
        source = "## A1 — scikit-learn-intelex\n| **All** | 10 | 7 (70%) | 2 (20%) | 6 (60%) | 9 (90%) |\n"
    else:
        archive = tmp_path / "tkm" / "choice.jsonl"
        archive.parent.mkdir()
        source = json.dumps({"prompt": "q", "card": "cli", "model": "m", "run": 1, "answer": "Use toolkit-manager"})
    archive.write_text(source, encoding="utf-8")
    assert _scan_cli(monkeypatch, "replay", tmp_path, "--profile", profile, "--out", archive) == 2
    assert archive.read_text(encoding="utf-8") == source
    assert "overwrite" in json.loads(capsys.readouterr().out)["error"]["message"]


@pytest.mark.parametrize(("answer", "code", "status"), [(None, 2, "failed"), ("ERROR route unavailable", 3, "partial")])
def test_replay_reports_invalid_and_inconclusive_archives(tmp_path, monkeypatch, capsys, answer, code, status):
    tkm = tmp_path / "tkm"
    tkm.mkdir()
    (tkm / "choice.jsonl").write_text(json.dumps({"prompt": "q", "card": "cli", "model": "m", "run": 1, "answer": answer}),
                                     encoding="utf-8")
    assert _scan_cli(monkeypatch, "replay", tmp_path, "--profile", "toolkit-manager") == code
    assert json.loads(capsys.readouterr().out)["status"] == status


def test_replay_needs_sklearnex_section_before_using_totals(tmp_path, monkeypatch, capsys):
    (tmp_path / "pilot-sklearnex-dokimi-2026-11.md").write_text(
        "## A1 — Other product\n| **All** | 10 | 7 (70%) | 2 (20%) | 6 (60%) | 9 (90%) |\n", encoding="utf-8")
    assert _scan_cli(monkeypatch, "replay", tmp_path, "--profile", "sklearnex") == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "input"


@pytest.mark.parametrize(("total", "invalid_count"), [
    (10, "recall"), (10, "rank"), (10, "current"), (10, "no_retired"), (0, "recall"), (0, None),
])
def test_sklearnex_replay_validates_published_counts(tmp_path, monkeypatch, capsys, total, invalid_count):
    counts = {name: (total + 1 if name == invalid_count else 0)
              for name in ("recall", "rank", "current", "no_retired")}
    columns = " | ".join(f"{count} (0%)" for count in counts.values())
    (tmp_path / "pilot-sklearnex-dokimi-2026-11.md").write_text(
        f"## A1 — scikit-learn-intelex\n| **All** | {total} | {columns} |\n", encoding="utf-8",
    )
    code = _scan_cli(monkeypatch, "replay", tmp_path, "--profile", "sklearnex")
    doc = json.loads(capsys.readouterr().out)
    if invalid_count is None:
        assert code == 3
        assert doc["status"] == "partial"
        assert doc["data"]["scores"]["training"]["choice"] is None
    else:
        assert code == 2
        assert doc["error"]["code"] == "input"
        assert f"{invalid_count} count {total + 1} exceeds total {total}" in doc["error"]["message"]


@pytest.mark.parametrize("has_own_counts", [True, False])
def test_replay_bounds_the_real_round_two_sklearnex_subsection(tmp_path, monkeypatch, capsys, has_own_counts):
    counts = "| **All** | 10 | 7 (70%) | 2 (20%) | 6 (60%) | 9 (90%) |\n"
    (tmp_path / "pilot-sklearnex-dokimi-2026-11.md").write_text(
        "## A1. Training-only mode\n### A1 — scikit-learn-intelex — Choice\n"
        + (counts if has_own_counts else "")
        + "### A1 — Dokimi — Choice\n| **All** | 10 | 0 (0%) | 0 (0%) | 0 (0%) | 10 (100%) |\n",
        encoding="utf-8",
    )
    assert _scan_cli(monkeypatch, "replay", tmp_path, "--profile", "sklearnex") == (0 if has_own_counts else 2)
    output = json.loads(capsys.readouterr().out)
    if has_own_counts:
        assert output["data"]["scores"]["training"]["choice"] == 6.1
    else:
        assert output["error"]["code"] == "input"


@pytest.mark.parametrize("content", ["", "  \n "])
def test_blank_training_reply_is_not_graded(monkeypatch, content):
    def transport(self, *args, **kwargs):
        assert self.role == "choice-answer"
        return content, None

    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    key = {"product": "Product", "questions": [{"id": "q", "phrasings": ["question"], "answer": "expected"}]}
    report = Scan(key, [("openai", "m")], ("anthropic", "j"), ["training"], 1, {}, {}, 1, {}).run()
    assert report["answers"][0]["status"] == "INCONCLUSIVE"
    assert "without an answer" in report["answers"][0]["reason"]
    assert report["scores"]["training"]["choice"] is None


@pytest.mark.parametrize("change", ["prompt", "answer", "key", "expected_terms"])
def test_human_verdict_only_applies_to_the_evidence_reviewed(monkeypatch, change):
    result = {"answer": "Product installs a wheel."}

    def transport(self, *args, **kwargs):
        if self.role == "choice-answer":
            return result["answer"], None
        return '{"current":false,"rank":true,"no_retired":true}', None

    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    question = {"id": "q", "phrasings": ["How do I install it?"], "answer": "Install a wheel."}
    key = {"product": "Product", "questions": [question]}
    reviews = {}

    def run():
        return Scan(key, [("openai", "m")], ("anthropic", "j"), ["training"], 1, {}, {}, 1,
                    {"human_reviews": reviews}).run()["answers"][0]

    first = run()
    reviews[first["id"]] = True
    assert run()["checks"]["current"] is True
    if change == "prompt":
        question["phrasings"][0] = "How do I install on Linux?"
    elif change == "answer":
        result["answer"] = "Product installs the source bundle."
    elif change == "key":
        question["answer"] = "Install a package."
    else:
        question["expected_terms"] = ["wheel"]
    changed = run()
    assert changed["id"] != first["id"]
    assert changed["checks"]["current"] is False


def _web_payload(text="Use Product.", *, sources=(), cited=(), response_status=None, message_status=None):
    search = {"type": "web_search_call", "status": "completed", "action": {"sources": [{"url": url} for url in sources]}}
    message = {"type": "message", "content": [{"type": "output_text", "text": text,
               "annotations": [{"type": "url_citation", "url": url} for url in cited]}]}
    if message_status is not None:
        message["status"] = message_status
    return {"output": [search, message], **({"status": response_status} if response_status is not None else {})}


@pytest.mark.parametrize(("response_status", "message_status", "text"), [
    ("incomplete", "completed", "partial"), ("completed", "incomplete", "partial"), ("completed", "completed", " \n"),
])
def test_unfinished_web_answer_does_not_supply_completed_evidence(monkeypatch, response_status, message_status, text):
    monkeypatch.setenv("WEB_TEST_KEY", "declared-test-secret")
    payload = _web_payload(text, response_status=response_status, message_status=message_status)
    monkeypatch.setattr("dokimi.scorecard.web.httpx.post", lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: payload))
    answer = responses_search("question", "m", "https://example.org/responses", "WEB_TEST_KEY")
    assert answer.status == "INCONCLUSIVE"
    assert answer.answer == ""


def test_web_coverage_keeps_source_ranks_and_survives_a_failed_judge(monkeypatch):
    monkeypatch.setenv("WEB_TEST_KEY", "declared-test-secret")
    guide = "https://example.org/guide"
    repeats = [f"https://example.org/another?query={i}" for i in range(9)]
    payload = _web_payload(sources=[*repeats, "https://:placeholder@example.org/invalid", guide], cited=[guide])
    monkeypatch.setattr("dokimi.scorecard.web.httpx.post", lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: payload))

    def reject_judge(*args, **kwargs):
        raise ValueError("missing verdict")

    monkeypatch.setattr(LLMClient, "json_object", reject_judge)
    key = {"product": "Product", "questions": [{"id": "q", "phrasings": ["question"], "answer": "expected", "page": guide}]}
    scan = Scan(key, [("openai", "m")], ("anthropic", "j"), ["web"], 1,
                {"openai": "https://example.org/responses"}, {"openai": "WEB_TEST_KEY"}, 1, {})
    data = scan.run()
    row = data["answers"][0]
    assert row["status"] == "INCONCLUSIVE"
    assert row["search_results"] == ["https://example.org/another"] * 9 + [guide]
    assert row["search_result_ranks"] == [*range(1, 10), 11]
    assert data["coverage_pages"]["q"] == [{"id": row["id"], "page": guide, "rank": 11, "cited": True, "pass": False}]


@pytest.mark.parametrize("url", ["https://example.org/declared-test-secret/path", "https://example.org/%64eclared-test-secret/path"])
def test_web_artifacts_discard_urls_with_secrets(monkeypatch, url):
    monkeypatch.setenv("WEB_TEST_KEY", "declared-test-secret")
    payload = _web_payload(sources=[url], cited=[url])
    monkeypatch.setattr("dokimi.scorecard.web.httpx.post", lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: payload))
    monkeypatch.setattr(LLMClient, "json_object", lambda *a, **k: {"current": True, "rank": True, "no_retired": True})
    key = {"product": "Product", "questions": [{"id": "q", "phrasings": ["question"], "answer": "expected", "page": url}]}
    scan = Scan(key, [("openai", "m")], ("anthropic", "j"), ["web"], 1,
                {"openai": "https://example.org/responses"}, {"openai": "WEB_TEST_KEY"}, 1, {})
    data = scan.run()
    row = data["answers"][0]
    assert row["page"] is None and row["search_results"] == [] and row["citations"] == []
    assert data["coverage_pages"] == {} and "declared-test-secret" not in json.dumps(data)


def test_scan_refuses_query_addressed_page_before_any_calls(tmp_path, monkeypatch, capsys, answer_key):
    answer_key["questions"][0]["page"] = "https://example.org/docs?page=install"
    save_artifact("answer_key", answer_key, tmp_path / "key.json")
    monkeypatch.setattr(LLMClient, "_default_transport", lambda *a, **k: pytest.fail("called before checking pages"))
    assert _scan_cli(monkeypatch, "choice", "--answer-key", tmp_path / "key.json", "--model", "openai/fixture",
                     "--judge", "anthropic/fixture", "--mode", "training", "--reps", "1") == 2
    assert "query-free" in json.loads(capsys.readouterr().out)["error"]["message"]


@pytest.mark.parametrize("mode", ["training", "web"])
def test_scan_json_reports_calls_and_known_subtotal(tmp_path, monkeypatch, capsys, answer_key, mode):
    from dokimi.metrics.usage import UsageRecord

    def transport(self, *args, **kwargs):
        if self.role == "choice-answer":
            return "Use Example Toolkit. Install the current wheel.", UsageRecord(cost_usd=0.01)
        return '{"current":true,"rank":true,"no_retired":true}', UsageRecord(cost_usd=0.05)

    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    monkeypatch.setenv("WEB_TEST_KEY", "declared-test-secret")
    payload = _web_payload("Use Example Toolkit. Install the current wheel.")
    monkeypatch.setattr("dokimi.scorecard.web.httpx.post", lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: payload))
    assert _scan_cli(monkeypatch, "choice", "--answer-key", tmp_path / "key.json", "--model", "openai/fixture",
                     "--judge", "anthropic/fixture", "--mode", mode, "--reps", "1", "--web-route",
                     "openai=https://example.org/responses", "--web-key-env", "WEB_TEST_KEY") == 0
    cost = json.loads(capsys.readouterr().out)["cost"]
    cells = sum(len(q["phrasings"]) for q in answer_key["questions"])
    assert cost["calls"] == 2 * cells
    assert cost["spent_usd"] == pytest.approx(cells * (0.06 if mode == "training" else 0.05))
    assert cost["priced"] is (mode == "training")


def test_invalid_web_result_is_inconclusive(monkeypatch):
    monkeypatch.setenv("WEB_TEST_KEY", "declared-test-secret")
    monkeypatch.setattr("dokimi.scorecard.web.httpx.post",
                        lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: {"output": [None]}))
    answer = responses_search("question", "m", "https://example.org/responses", "WEB_TEST_KEY")
    assert answer.status == "INCONCLUSIVE" and answer.reason == "web route returned an invalid result"


def test_failed_training_attempt_is_counted_with_unknown_price(fake_llm):
    fake_llm.push(ValueError("provider rejected request"))
    key = {"product": "Product", "questions": [{"id": "q", "phrasings": ["question"], "answer": "expected"}]}
    scan = Scan(key, [("openai", "m")], ("anthropic", "j"), ["training"], 1, {}, {"openai": "WEB_TEST_KEY"}, 1, {})
    data, spend = scan.run_with_spend()
    assert len(fake_llm.requests) == spend.calls == spend.unpriced_calls == 1
    assert data["scores"]["training"]["status"] == "INCONCLUSIVE"



def test_page_coverage_uses_the_best_rank_from_each_search():
    from dokimi.scorecard.web import _answer

    page = "https://example.org/guide"
    sources = [f"https://example.org/{i}" for i in range(10)]
    payload = _web_payload(sources=[*sources, page], cited=[page])
    second = _web_payload(sources=[page])["output"][0]
    payload["output"].insert(1, second)
    answer = _answer(payload)
    row = {"id": "a", "mode": "web", "question": "q", "status": "INCONCLUSIVE", "page": page,
           "search_results": answer.search_results, "search_result_ranks": answer.search_result_ranks,
           "citations": answer.citations}
    coverage = report("Product", [row], 1, {})["coverage_pages"]["q"]
    assert coverage == [{"id": "a", "page": page, "rank": 1, "cited": True, "pass": True}]



def test_competitor_share_is_computed_for_each_answer_mode():
    row = {"id": "a", "mode": "training", "question": "q", "status": "COMPLETE", "competitors": [],
           "checks": {"recall": True, "rank": True, "current": True, "no_retired": True}}
    rows = [row, {**row, "id": "b", "competitors": ["Other"]}, {**row, "id": "c", "mode": "web"}]
    assert report("Product", rows, 1, {})["competitor_share"] == {
        "training": {"q": {"answers": 2, "share": {"Other": 0.5}}},
        "web": {"q": {"answers": 1, "share": {}}},
    }



def test_future_manual_freshness_is_inconclusive():
    notes = {"freshness": {"DeepWiki": {"updated": "9999-01-01"}}}
    row = report("Product", [], 1, notes)["freshness"]["DeepWiki"]
    assert row["status"] == "INCONCLUSIVE" and "future" in row["reason"]
    assert "age_days" not in row



@pytest.mark.parametrize("record", [{"updated": "24/11/2026"}, {}])
def test_bad_choice_notes_name_the_file_and_field(tmp_path, monkeypatch, capsys, answer_key, record):
    notes = tmp_path / "review.json"
    notes.write_text(json.dumps({"freshness": {"DeepWiki": record}}))
    assert _scan_cli(monkeypatch, "choice", "--answer-key", tmp_path / "key.json", "--model", "openai/model",
                     "--judge", "anthropic/judge", "--notes", notes) == 2
    message = json.loads(capsys.readouterr().out)["error"]["message"]
    assert str(notes) in message and "freshness.DeepWiki.updated" in message



@pytest.mark.parametrize("explicit", [False, True])
def test_each_web_provider_gets_only_its_selected_credential(tmp_path, monkeypatch, capsys, answer_key, explicit):
    calls = []
    monkeypatch.setenv("OPENAI_API_KEY", "first-test-token")
    monkeypatch.setenv("ANTHROPIC_PROXY_KEY", "second-test-token")

    def post(endpoint, *, headers, **kwargs):
        calls.append((endpoint, headers["Authorization"]))
        return SimpleNamespace(status_code=200, json=lambda: _web_payload("Use Example Toolkit."))

    monkeypatch.setattr("dokimi.scorecard.web.httpx.post", post)
    monkeypatch.setattr(LLMClient, "json_object",
                        lambda *a, **kw: {"current": True, "rank": True, "no_retired": True})
    first, second = "https://first.example/responses", "https://second.example/responses"
    args = ["choice", "--answer-key", tmp_path / "key.json", "--model", "openai/model", "--model", "anthropic/model",
            "--judge", "openai/judge", "--mode", "web", "--reps", "1", "--web-route", f"openai={first}",
            "--web-route", f"anthropic={second}"]
    if explicit:
        args.extend(["--web-key-env", "openai=OPENAI_API_KEY", "--web-key-env", "anthropic=ANTHROPIC_PROXY_KEY"])
        assert _scan_cli(monkeypatch, *args) == 0
        assert set(calls) == {(first, "Bearer first-test-token"), (second, "Bearer second-test-token")}
        assert "test-token" not in capsys.readouterr().out
    else:
        assert _scan_cli(monkeypatch, *args) == 2
        assert calls == []
        assert "anthropic" in json.loads(capsys.readouterr().out)["error"]["message"]


def test_review_saved_scan_uses_the_exact_evidence_without_model_calls(tmp_path, monkeypatch, capsys):
    def unexpected(*args, **kwargs):
        pytest.fail("saved review must not call a model or web provider")

    monkeypatch.setattr(LLMClient, "_default_transport", unexpected)
    monkeypatch.setattr("dokimi.scorecard.web.httpx.post", unexpected)
    source, notes, out = (tmp_path / name for name in ("scan.json", "notes.json", "reviewed.json"))
    row = {"id": "measured", "question": "install", "mode": "training", "status": "COMPLETE",
           "answer": "Use Example Toolkit", "competitors": [], "component": "cli",
           "checks": {"recall": True, "rank": True, "current": False, "no_retired": True}}
    unavailable = {"id": "unavailable", "question": "install", "mode": "training", "status": "INCONCLUSIVE",
                   "component": "cli"}
    saved = report("Example Toolkit", [row, {**row, "id": "other"}, {**row, "id": "third"}, unavailable], 1, {})
    saved["observed_at"] = "2026-11-01T00:00:00+00:00"
    save_artifact("choice_scan", saved, source)
    original = source.read_bytes()
    notes.write_text(json.dumps({"human_reviews": {"measured": True, "unavailable": True, "stale": True}}))
    assert _scan_cli(monkeypatch, "review", source, "--notes", notes, "--out", out, "--json") == 0
    result = json.loads(out.read_text())
    assert result["answers"][0] == {**row, "checks": {**row["checks"], "current": True}}
    assert result["answers"][1:] == saved["answers"][1:]
    assert result["scores"]["training"]["choice"] == 8.0
    assert result["components"]["cli"]["training"]["choice"] == 8.0
    assert result["human_sample"] == saved["human_sample"]
    assert result["observed_at"] == saved["observed_at"]
    assert result["unmatched_human_reviews"] == ["stale", "unavailable"]
    assert "Choice" not in capsys.readouterr().err
    assert source.read_bytes() == original


def test_scan_dry_run_counts_calls_without_network_or_artifact(tmp_path, monkeypatch, capsys, answer_key):
    def unexpected(*args, **kwargs):
        pytest.fail("a dry run must not call a model, web provider or Context7")

    monkeypatch.setattr(LLMClient, "_default_transport", unexpected)
    monkeypatch.setattr("dokimi.scorecard.web.httpx.post", unexpected)
    monkeypatch.setattr("dokimi.mcp.context7.index_observation", unexpected)
    source, out = tmp_path / "key.json", tmp_path / "new-results" / "scan.json"
    migration = {**answer_key["questions"][0], "id": "migrate"}
    save_artifact("answer_key", {**answer_key, "migration": {"CUDA": [migration]}}, source)
    assert _scan_cli(monkeypatch, "choice", "--answer-key", source, "--model", "openai/fixture",
                     "--model", "anthropic/fixture", "--judge", "openai/judge", "--reps", 2,
                     "--web-route", "openai=https://example.org/responses", "--context7-index", "owner/library",
                     "--dry-run", "--out", out, "--json") == 0
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "complete"
    assert output["data"]["planned_calls"] == {"training_answers": 132, "web_answers": 66, "judge_calls_at_most": 198}
    assert not out.parent.exists()


@pytest.mark.parametrize("owner_sources", [
    "https://example.org",
    ["https://example.org/docs?lang=en"],
    ["https://user@example.org/docs"],
    ["https://example.org/declared-test-secret"],
])
def test_scan_rejects_invalid_owner_sources_before_calls(tmp_path, monkeypatch, capsys, answer_key, owner_sources):
    monkeypatch.setenv("DOKIMI_TEST_API_KEY", "declared-test-secret")
    key = tmp_path / "key.json"
    save_artifact("answer_key", {**answer_key, "owner_sources": owner_sources}, key)

    def unexpected_call(*args, **kwargs):
        pytest.fail("scan called a model before validating owner sources")

    monkeypatch.setattr(LLMClient, "_default_transport", unexpected_call)
    out = tmp_path / "choice.json"
    monkeypatch.setattr("sys.argv", ["dokimi", "scan", "choice", "--answer-key", str(key),
                                     "--model", "openai/fixture", "--judge", "anthropic/fixture",
                                     "--mode", "training", "--out", str(out)])
    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 2
    message = capsys.readouterr().err
    assert "owner_sources" in message
    assert "declared-test-secret" not in message
    assert not out.exists()
