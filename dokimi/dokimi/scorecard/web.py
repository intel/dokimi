# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Web-enabled model calls through a Responses-compatible provider route."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Iterable
from urllib.parse import unquote, urlsplit, urlunsplit

import httpx

from dokimi.files import InputError
from dokimi.harnesses.solver_stream import redact


@dataclass
class WebAnswer:
    status: str
    reason: str = ""
    answer: str = ""
    citations: list[str] = field(default_factory=list)
    search_results: list[str] = field(default_factory=list)
    search_result_ranks: list[int] = field(default_factory=list)
    calls: int = 0


def public_url(value: Any, *, secrets: Iterable[str] = ()) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value)
        if url.scheme not in {"https", "http"} or not url.hostname or url.username is not None:
            return None
        _ = url.port  # validate numeric range before using the authority
    except ValueError:
        return None
    clean = urlunsplit((url.scheme, url.netloc, url.path, "", ""))
    forms = f"{clean}\n{unquote(clean)}"
    return clean if redact(forms, secrets) == forms else None


def check_route(endpoint: str) -> None:
    try:
        route = urlsplit(endpoint)
        _ = route.port
    except ValueError as exc:
        raise InputError("web route must have a valid host and numeric port") from exc
    if route.scheme != "https":
        raise InputError("web routes must use HTTPS")
    if public_url(endpoint) != endpoint:
        raise InputError("web route URL must omit credentials, query and fragment")


def responses_search(prompt: str, model: str, endpoint: str | None, key_env: str) -> WebAnswer:
    if endpoint is None:
        return WebAnswer("NOT RUN", "no web-search route configured for this model provider")
    check_route(endpoint)
    key = os.environ.get(key_env)
    if not key:
        return WebAnswer("INCONCLUSIVE", f"missing web route credential in {key_env}")
    try:
        reply = httpx.post(endpoint, headers={"Authorization": f"Bearer {key}"}, timeout=180, json={
            "model": model, "input": prompt, "tools": [{"type": "web_search"}], "tool_choice": "required",
            "include": ["web_search_call.action.sources"],
        })
    except (httpx.HTTPError, httpx.InvalidURL):
        return WebAnswer("INCONCLUSIVE", "could not reach web route", calls=1)
    if reply.status_code in {400, 404, 501} and any(term in reply.text.lower() for term in ("web_search", "not supported", "not found")):
        return WebAnswer("NOT RUN", "route cannot provide web-search tool output", calls=1)
    if reply.status_code != 200:
        return WebAnswer("INCONCLUSIVE", f"web route returned HTTP {reply.status_code}", calls=1)
    try:
        answer = _answer(reply.json())
    except (AttributeError, KeyError, ValueError, TypeError):
        return WebAnswer("INCONCLUSIVE", "web route returned an invalid result", calls=1)
    answer.calls = 1
    return answer


def _answer(data: dict[str, Any]) -> WebAnswer:
    output = data.get("output", [])
    messages = [item for item in output if item.get("type") == "message"]
    if any(item.get("status", "completed") != "completed" for item in (data, *messages)):
        return WebAnswer("INCONCLUSIVE", "web route did not complete the answer")
    searches = [item for item in output if item.get("type") == "web_search_call" and item.get("status") == "completed"]
    if not searches:
        return WebAnswer("NOT RUN", "model reply did not contain a completed web search")
    content = [part for item in messages for part in item.get("content", []) if part.get("type") == "output_text"]
    text = "\n".join(part["text"] for part in content)
    if not text.strip():
        return WebAnswer("INCONCLUSIVE", "web search completed without an answer")
    cited = [a.get("url") for part in content for a in part.get("annotations", []) if a.get("type") == "url_citation"]
    sources = [source.get("url") for item in searches for source in item.get("action", {}).get("sources", [])]
    retrieved = [(rank, url) for rank, value in enumerate(sources, 1) if (url := public_url(value))]
    return WebAnswer("COMPLETE", answer=text, citations=list(dict.fromkeys(url for value in cited if (url := public_url(value)))),
                     search_results=[url for _, url in retrieved], search_result_ranks=[rank for rank, _ in retrieved])
