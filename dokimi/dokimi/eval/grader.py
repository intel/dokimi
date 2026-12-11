# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The grader loop the single judge and the panel share (#229 P1-4).

A grade is one prompt through :func:`dokimi.judged.judged_reply` (redraws, replay, the
format reminder at pinned sampling), with each reply's usage counted in a
:class:`GraderUsage`. :func:`read_scores` is the reply check both graders make. Prompts, weights and how votes combine stay with :class:`~dokimi.eval.judge.Judge`
and :class:`~dokimi.eval.panel.JudgePanel`.
"""

from __future__ import annotations

import math
import threading
from dataclasses import replace
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, TypeVar

from dokimi.eval.rubric import FORMAT_REMINDER
from dokimi.judged import judged_reply
from dokimi.llm_json import extract_json_object
from dokimi.metrics.usage import UsageRecord
from dokimi.spend import Spend

T = TypeVar("T")

#: One grading call: ``send(prompt, draw=n, cache_if=check) -> (reply text, usage or None)``.
Send = Callable[..., Tuple[str, Optional[UsageRecord]]]


class GraderUsage:
    """A grader's calls, tokens and dollars, its redrawn judgements and the model names its aliases
    resolved to. Thread-safe: the graders call from a pool."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._spend = Spend()
        self._redrawn = 0
        self._resolved: set = set()

    def add(self, usage: Any) -> None:
        """Count one call; a reply with no ``UsageRecord`` is a call with no price."""
        row = usage if isinstance(usage, UsageRecord) else None
        with self._lock:
            self._spend.add_call(row)
            if row is not None:
                self._resolved.update(n for n in row.resolved_model.split(",") if n)

    def note_redraw(self) -> None:
        with self._lock:
            self._redrawn += 1

    def reset(self) -> None:
        """Zero the calls, tokens, dollars and redraws, and forget the resolved model names: what is
        counted after it is one batch's or one rep's own."""
        with self._lock:
            self._spend, self._redrawn, self._resolved = Spend(), 0, set()

    def resolved_models(self) -> List[str]:
        with self._lock:
            return sorted(self._resolved)

    def metrics(self) -> Dict[str, Any]:
        """The ``judge_metrics`` block, by :mod:`dokimi.spend`'s rule.

        ``cost_usd`` is the priced calls' sum, with ``cost_known_calls`` of ``calls`` priced, and
        ``null`` (not 0.0) when none was. A call replayed from the response cache is counted in
        ``replayed_calls`` and adds no tokens and no dollars.
        """
        with self._lock:
            spend, redrawn = replace(self._spend), self._redrawn
        return {
            "calls": spend.calls, "replayed_calls": spend.replayed_calls,
            "cost_known_calls": spend.priced_calls, "cost_usd": spend.known_usd,
            "prompt_tokens": spend.prompt_tokens, "completion_tokens": spend.completion_tokens,
            "total_tokens": spend.total_tokens, "redrawn_judgements": redrawn,
        }


def is_pinned(temperature: Optional[float], seed: Optional[int]) -> bool:
    """Sampling is pinned when either knob is set: a redraw of the same prompt then repeats the reply."""
    return temperature is not None or seed is not None


def grade(send: Send, prompt: str, parse: Callable[[str], Optional[T]], *, pinned: bool,
          usage: GraderUsage, label: str, draw: int = 0) -> T:
    """``parse`` of the first reply to *prompt* that parses, each reply's usage counted in *usage*.

    A malformed reply is a formatting failure, not a verdict: it is redrawn (``judged_reply``:
    attempt ``i`` of draw ``draw`` asks ``draw * 3 + i``), with the format reminder when *pinned*.

    Raises:
        Unparseable: no attempt parsed. Errors from *send* itself propagate as-is.
    """
    def ask(text: str, *, draw: int, cache_if: Callable[[str], bool]) -> str:
        reply, row = send(text, draw=draw, cache_if=cache_if)
        usage.add(row)
        return reply

    value, _ = judged_reply(ask, prompt, parse, pinned=pinned, draw=draw, label=label,
                            reminder=FORMAT_REMINDER,
                            on_redraw=usage.note_redraw)
    return value


def check_scores(scores: Dict[str, Any], dims: Iterable[str]) -> None:
    """Make each of *dims* in *scores* a float on the 0-100 scale, in place.

    A non-numeric value ("N/A", true, NaN, Infinity, an integer past the float range) is a
    formatting failure, so it raises and the reply is re-drawn. A numeric string ("7") is read
    as a number, and a finite number off the scale is clamped. Every score is stored as a float,
    so 80 and "80" end up the same.
    """
    for dim in dims:
        value = scores[dim]
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise ValueError(f"Judge score {dim!r} is not a number: {value!r}")
        try:
            number = float(value)
        except ValueError:
            raise ValueError(f"Judge score {dim!r} is not a number: {value!r}") from None
        except OverflowError:  # an integer literal past the float range
            number = math.inf
        if not math.isfinite(number):
            raise ValueError(f"Judge score {dim!r} is not finite: {value!r}")
        scores[dim] = min(max(number, 0.0), 100.0)


def read_scores(raw: str, required: Sequence[str], numeric: Iterable[str]) -> Dict[str, Any]:
    """The reply's JSON object, holding every key of *required*, with each of *numeric* checked
    by :func:`check_scores`.

    Raises:
        ValueError: no JSON object, a missing key or an unusable score: the reply is redrawn.
    """
    scores = extract_json_object(raw)
    missing = [k for k in required if k not in scores]
    if missing:
        raise ValueError(f"Missing keys in judge response: {missing}")
    check_scores(scores, numeric)
    return scores

