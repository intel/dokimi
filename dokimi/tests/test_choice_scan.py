# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from dokimi import cli
from dokimi.artifacts import save_artifact
from dokimi.novelty.client import LLMClient
from dokimi.scorecard.choice import Scan, report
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
           "questions": [{"id": "q", "phrasings": ["How do I install?"], "answer": "Install the current wheel", "page": guide}]}
    report = Scan(key, [("openai", "m")], ("anthropic", "judge"), ["web"], 1,
                  {"openai": "https://example.org/responses"}, "WEB_TEST_KEY", 1, {}).run()
    data = save_artifact("choice_scan", report, tmp_path / "scan.json")
    assert data["scores"]["web"]["choice"] == (10.0 if good else 3.0)
    assert data["coverage_pages"]["q"][0]["pass"] is True
    assert data["answers"][0]["citations"] == [guide]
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
    assert data["competitor_share"]["migrate"]["share"] == {"Other Toolkit": 1.0}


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
    monkeypatch.setattr(LLMClient, "json_object",
                        lambda *args, **kwargs: {"current": True, "rank": True, "no_retired": True})
    monkeypatch.setattr("sys.argv", ["dokimi", "scan", "choice", "--answer-key", str(tmp_path / "key.json"),
                                     "--model", "openai/fixture", "--judge", "anthropic/fixture", "--reps", "1",
                                     "--mode", "web", "--web-route", f"openai={endpoint}", "--web-key-env",
                                     "WEB_TEST_KEY", "--json"])
    cli.main()
    data = json.loads(capsys.readouterr().out)["data"]
    assert data["scores"]["web"]["choice"] == 10.0
    assert data["scores"]["training"]["status"] == "NOT RUN"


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
