# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Parse the result object ``claude -p`` prints (``json``, or the last ``type: result`` ``stream-json`` event)."""

from __future__ import annotations

import json
from typing import Optional

from dokimi.llm_json import _outer_block
from dokimi.measure import as_float
from dokimi.metrics.usage import UsageRecord


def session_price(result: dict) -> float | None:
    """The terminal Claude session quote in USD, including helper models and subagents."""
    cost = as_float(result.get("total_cost_usd"))
    return cost if cost is not None and cost >= 0 else None


def _parse_claude_json(stdout: str, task: str, model: str, latency: float) -> Optional[UsageRecord]:
    """Parse the ``claude -p`` result object into a :class:`UsageRecord`.

    ``--output-format json`` prints the result object alone; ``stream-json``
    prints it as the final ``type: result`` event (see :func:`result_event`).
    It carries ``total_cost_usd``, a nested ``usage`` block (input/output/cache
    tokens), ``modelUsage`` (the same, per model), ``duration_ms``, ``ttft_ms``,
    and ``num_turns``. Tokens are summed over ``modelUsage`` when it is there:
    ``usage`` covers the parent session only, while ``total_cost_usd`` and
    ``modelUsage`` also cover helper models and subagents. Returns ``None``
    when there is no result object (the elapsed wall-clock ``latency`` is used
    as a fallback for ``latency_sec``).
    """
    obj = result_event(stdout)
    if obj is None:
        return None
    if not model:  # no --model: record what the CLI actually used, not ""
        model = _main_model(obj.get("modelUsage"))
    input_tokens, output_tokens, cache_read, cache_write = _tokens(obj)
    duration_ms = obj.get("duration_ms")
    ttft_ms = obj.get("ttft_ms")
    cost = session_price(obj)
    return UsageRecord(
        prompt_tokens=input_tokens,
        completion_tokens=output_tokens,
        total_tokens=input_tokens + output_tokens,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        cost_usd=cost,
        latency_sec=(duration_ms / 1000.0) if duration_ms is not None else latency,
        ttft_sec=(ttft_ms / 1000.0) if ttft_ms is not None else None,
        model=model,
        provider="claude-code",
        n_calls=_count(obj.get("num_turns")) or 1,
        cost_known_calls=1 if cost is not None else 0,
    )


def _tokens(obj: dict) -> tuple[int, int, int, int]:
    """Input, output, cache-read and cache-write tokens of a result object."""
    counts = token_counts(obj)
    return counts[1] if counts is not None else (0, 0, 0, 0)


_FIELDS = ("input", "output", "cache_read", "cache_write")
_TREE_KEYS = {"input": "inputTokens", "output": "outputTokens", "cache_read": "cacheReadInputTokens",
              "cache_write": "cacheCreationInputTokens"}  # the modelUsage spelling
_MAIN_KEYS = {"input": "input_tokens", "output": "output_tokens", "cache_read": "cache_read_input_tokens",
              "cache_write": "cache_creation_input_tokens"}  # the usage spelling


def _usage_blocks(obj: dict) -> Optional[tuple[str, dict[str, str], list[dict]]]:
    """``(scope, field keys, the blocks summed)`` of a result object, ``None`` without usage."""
    by_model = obj.get("modelUsage")
    per_model = [m for m in by_model.values() if isinstance(m, dict) and any(k in m for k in _TREE_KEYS.values())] \
        if isinstance(by_model, dict) else []
    if per_model:
        return "tree", _TREE_KEYS, per_model
    usage = obj.get("usage")
    if not isinstance(usage, dict) or not usage:
        return None
    return "main", _MAIN_KEYS, [usage]


def token_counts(obj: dict) -> Optional[tuple[str, tuple[int, int, int, int]]]:
    """``(scope, (input, output, cache_read, cache_write))`` of a result object, ``None`` without usage.

    ``scope`` is ``"tree"`` when summed over ``modelUsage`` (the scope of
    ``total_cost_usd``), ``"main"`` when only the parent's ``usage`` is there.
    """
    found = _usage_blocks(obj)
    if found is None:
        return None
    scope, keys, blocks = found

    i, o, r, w = (sum(_count(b.get(keys[f])) or 0 for b in blocks) for f in _FIELDS)
    return scope, (i, o, r, w)


def _count(value: object) -> int | None:
    """*value* as a count when it is a finite number of 0 or more, else ``None`` (not reported).

    A bool, a string, NaN, an infinity, a negative and a non-scalar are not counts.
    A whole number is kept exactly, also past the range of a float.
    """
    if isinstance(value, int) and not isinstance(value, bool):
        return value if value >= 0 else None
    num = as_float(value)
    if num is None or num < 0:
        return None
    return int(num)  # count-ok: num is a finite float of 0 or more (as_float, checked above)


def reported_counts(obj: dict) -> frozenset[str]:
    """The fields (``input``, ``output``, ``cache_read``, ``cache_write``) that every summed block carries.

    A total without one is unknown, not 0: a block that lacks the field would add a made-up 0 to the sum.
    A ``modelUsage`` entry with no token count at all (a cost-only model) is not a summed block.
    """
    found = _usage_blocks(obj)
    if found is None:
        return frozenset()
    _, keys, blocks = found
    return frozenset(f for f in _FIELDS if all(_count(b.get(keys[f])) is not None for b in blocks))


def _main_model(model_usage: object) -> str:
    """The ``modelUsage`` entry that cost the most (the first key may be a helper model).

    A ``costUSD`` that is not a finite number of 0 or more counts as 0.
    """
    if not isinstance(model_usage, dict) or not model_usage:
        return ""

    def cost(item: tuple) -> float:
        entry = item[1] if isinstance(item[1], dict) else {}
        usd = as_float(entry.get("costUSD"))
        # mutation-ok[shift-boundary]: a cost of 0 counts as 0 on either side of the boundary
        return usd if usd is not None and usd >= 0 else 0.0

    return str(max(model_usage.items(), key=cost)[0])


def _last_json_object(text: str) -> Optional[dict]:
    """Return the last top-level JSON object printed on stdout, if any."""
    if not text:
        return None
    # The result object is normally the final non-empty line.
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                return json.loads(line)
            except ValueError:  # not JSON, or a number past the digit limit
                continue
    # Fall back to the last {...} span anywhere in the output.
    block = _outer_block(text, "{", "}")
    if block is not None:
        try:
            return json.loads(block)
        except ValueError:  # not JSON, or a number past the digit limit
            return None
    return None


def result_event(stdout: str) -> Optional[dict]:
    """The result object, from ``json`` output or a ``stream-json`` stream.

    In a stream the last line is not necessarily the result: a CLI that was
    killed or crashed ends on an ``assistant`` or ``system`` event, and taking
    the last object would read a partial run as a finished one. So the last
    ``type: result`` event wins, and a stream without one has no result. An
    object with no ``type`` at all is the older bare ``json`` shape.
    """
    typed = False
    for line in reversed((stdout or "").splitlines()):
        line = line.strip()
        if not (line.startswith("{") and line.endswith("}")):
            continue
        try:
            obj = json.loads(line)
        except ValueError:  # not JSON, or a number past the digit limit
            continue
        if not isinstance(obj, dict):
            continue
        if obj.get("type") == "result":
            return obj
        typed = typed or "type" in obj
    return None if typed else _last_json_object(stdout)


def solver_error(stdout: str, edited: bool = False) -> Optional[str]:
    """Why the CLI made no attempt at all, or ``None`` if it made one.

    No result object on stdout is a CLI that died; it counts as no attempt only
    while the work tree is untouched (*edited* false). After real edits (a node
    out-of-memory, the kernel OOM killer) the verifier decides, as for any error
    after an attempt.

    Missing or rejected credentials, a flagged first request or an unknown model
    id end a run with ``is_error`` before any output: a tooling failure, which
    the runner leaves out like a harness error. An error *after* an attempt (a
    529 at turn 40, ``prompt_too_long`` from a skill arm reading too much) is
    the arm's outcome and is scored; :func:`terminal_reason` records it.
    """
    obj = result_event(stdout)
    if obj is None:
        return None if edited else "no result object on stdout"
    if not (obj.get("is_error") or obj.get("terminal_reason") == "api_error"):
        return None
    usage = obj.get("usage")
    output_tokens = (_count(usage.get("output_tokens")) or 0) if isinstance(usage, dict) else 0
    # mutation-ok[bump-int]: a missing count is 0 or 1 turns here, and neither is above 1
    if output_tokens > 0 and (_count(obj.get("num_turns")) or 0) > 1:
        return None  # it tried; the error ends an attempt, it does not replace one
    errors = obj.get("errors")
    errors = errors if isinstance(errors, list) else []
    message = str(obj.get("result") or "").strip() or "\n".join(str(e) for e in errors).strip()
    first = message.splitlines()[:1]
    return f"{obj.get('terminal_reason') or obj.get('subtype') or 'error'}: {first[0] if first else ''}"[:300]


def terminal_reason(stdout: str) -> Optional[str]:
    """How the CLI ended the run (``terminal_reason``, else ``subtype``), for every row."""
    obj = result_event(stdout)
    if obj is None:
        return None
    reason = obj.get("terminal_reason") or obj.get("subtype")
    return str(reason) if reason else None
