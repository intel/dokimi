# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
from types import SimpleNamespace

import pytest

from dokimi.artifacts import save_artifact
from dokimi.novelty.client import LLMClient
from dokimi.scorecard.choice import Scan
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
