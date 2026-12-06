# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Web-enabled model calls through a Responses-compatible provider route."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from dokimi.files import InputError


@dataclass
class WebAnswer:
    status: str
    reason: str = ""
    answer: str = ""
    citations: list[str] = field(default_factory=list)
    search_results: list[str] = field(default_factory=list)


def public_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value)
        if url.scheme in {"https", "http"} and url.hostname and not url.username:
            authority = url.netloc
            return urlunsplit((url.scheme, authority, url.path, "", ""))
    except ValueError:
        return None
    return None


def responses_search(prompt: str, model: str, endpoint: str | None, key_env: str) -> WebAnswer:
    if endpoint is None:
        return WebAnswer("NOT RUN", "no web-search route configured for this model provider")
    if public_url(endpoint) != endpoint:
        raise InputError("web route URL must omit credentials, query and fragment")
    key = os.environ.get(key_env)
    if not key:
        return WebAnswer("INCONCLUSIVE", f"missing web route credential in {key_env}")
    try:
        reply = httpx.post(endpoint, headers={"Authorization": f"Bearer {key}"}, timeout=180, json={
            "model": model, "input": prompt, "tools": [{"type": "web_search"}], "tool_choice": "required",
            "include": ["web_search_call.action.sources"],
        })
    except httpx.HTTPError:
        return WebAnswer("INCONCLUSIVE", "could not reach web route")
    if reply.status_code in {400, 404, 501} and any(term in reply.text.lower() for term in ("web_search", "not supported", "not found")):
        return WebAnswer("NOT RUN", "route cannot provide web-search tool output")
    if reply.status_code != 200:
        return WebAnswer("INCONCLUSIVE", f"web route returned HTTP {reply.status_code}")
    try:
        return _answer(reply.json())
    except (AttributeError, KeyError, ValueError, TypeError):
        return WebAnswer("INCONCLUSIVE", "web route returned an invalid result")


def _answer(data: dict[str, Any]) -> WebAnswer:
    output = data.get("output", [])
    searches = [item for item in output if item.get("type") == "web_search_call" and item.get("status") == "completed"]
    if not searches:
        return WebAnswer("NOT RUN", "model reply did not contain a completed web search")
    content = [part for item in output if item.get("type") == "message"
               for part in item.get("content", []) if part.get("type") == "output_text"]
    text = "\n".join(part["text"] for part in content)
    if not text:
        return WebAnswer("INCONCLUSIVE", "web search completed without an answer")
    cited = [a.get("url") for part in content for a in part.get("annotations", []) if a.get("type") == "url_citation"]
    retrieved = [source.get("url") for item in searches for source in item.get("action", {}).get("sources", [])]
    return WebAnswer("COMPLETE", answer=text, citations=_urls(cited), search_results=_urls(retrieved))


def _urls(values: list[Any]) -> list[str]:
    return list(dict.fromkeys(url for value in values if (url := public_url(value))))
