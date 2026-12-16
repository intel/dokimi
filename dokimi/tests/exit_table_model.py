# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The fault-injecting model behind every row of the exit-code table (``tests/test_exit_table.py``).

One ``dokimi.llm.use_adapter`` fake stands behind every command. A command's ``base`` makes the reply text and
the scenario decides what else the model does: price the reply, raise, or not.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable, Optional

from dokimi import llm
from dokimi.metrics.usage import UsageRecord

CallFault = Callable[[int, int, int], Optional[BaseException]]


class AuthenticationError(Exception):
    """Named as litellm's: ``llm.is_retryable`` says False and a run stops on it."""


class RateLimitError(Exception):
    """Named as litellm's: ``llm.is_retryable`` says True."""


class Surprise(Exception):
    """A type no layer expects."""


@dataclass(frozen=True)
class Scenario:
    """What the model does. ``cap`` is the ``--max-usd`` of the cell, in units of one call's price."""

    id: str
    cost: Callable[[int, int], Optional[float]]  # (k-th successful reply, first unpriced one) -> price, None: no price
    fault: CallFault  # (prompt number, attempt, the prompt aimed at) -> an error to raise
    cap: Optional[float]  # None: the row's own cap (S6)
    summary: str


def _never(_prompt: int, _attempt: int, _target: int) -> None:
    return None


def _auth_on_target(prompt: int, _attempt: int, target: int) -> Optional[BaseException]:
    return AuthenticationError("invalid api key") if prompt == target else None


def _auth_always(_prompt: int, _attempt: int, _target: int) -> BaseException:
    return AuthenticationError("invalid api key")


def _transient_once(prompt: int, attempt: int, target: int) -> Optional[BaseException]:
    return RateLimitError("429 rate limit") if (prompt, attempt) == (target, 1) else None


def _transient_always(prompt: int, _attempt: int, target: int) -> Optional[BaseException]:
    return RateLimitError("429 rate limit") if prompt == target else None


def _surprise(prompt: int, _attempt: int, target: int) -> Optional[BaseException]:
    return Surprise("the provider returned something unforeseen") if prompt == target else None


def _priced(_k: int, _first_unpriced: int) -> float:
    return 1.0


def _unpriced_from(k: int, first_unpriced: int) -> Optional[float]:
    return 1.0 if k < first_unpriced else None


def _unpriced(_k: int, _first_unpriced: int) -> None:
    return None


SCENARIOS = [
    Scenario("S0", _priced, _never, 1000.0, "every call succeeds and is priced, the cap is not reached"),
    Scenario("S1", _priced, _never, 2.0, "the cap is reached partway, every call that ran succeeded"),
    Scenario("S2", _unpriced_from, _never, 1000.0, "from some reply on a call has no price"),
    Scenario("S3", _priced, _auth_on_target, 1000.0, "one prompt fails with a permanent error, the others succeed"),
    Scenario("S4", _priced, _auth_always, 1000.0, "every call fails with a permanent error"),
    Scenario("S5", _priced, _transient_once, 1000.0, "one transient failure that the retry absorbs"),
    Scenario("S6", _priced, _transient_always, None,
             "one early prompt fails on every attempt, then the cap is reached"),
    Scenario("S7", _priced, _surprise, 1000.0, "one prompt raises a type nobody expects"),
    Scenario("S8", _unpriced, _never, 1000.0, "the very first call has no price"),
]
BY_ID = {s.id: s for s in SCENARIOS}

MakeReply = Callable[[llm.Request, str, UsageRecord], llm.Reply]


class FaultModel:
    """The fake: ``base`` makes the text, the scenario prices it or raises.

    A prompt is numbered at its first sight, so a retry of it is the same prompt and a fault keyed on a prompt
    survives the retry loop. A retry is told from a later independent call with the same prompt by the Request
    object, which the retry loop reuses. Replies are priced in the order they are made.
    """

    def __init__(self, base: Callable[[llm.Request], Any], scenario: Scenario, target: int = 2,
                 make_reply: Optional[MakeReply] = None, select: Optional[Callable[[llm.Request], bool]] = None,
                 first_unpriced: int = 2):
        self.base, self.scenario, self.target, self.make_reply = base, scenario, target, make_reply
        self.select = select  # a fault reaches only the prompts this accepts (a kind of call); None: every prompt
        self.first_unpriced = first_unpriced
        self.requests: list[llm.Request] = []
        self.successes = 0
        self.faulted: list[tuple[int, int]] = []  # (prompt number, attempt) of each call that raised an injected fault
        self.recovered: list[tuple[int, int]] = []  # (prompt number, attempt) of each reply to a request that had raised
        self._faulted_requests: set[int] = set()  # ids of requests that raised; ``requests`` keeps them alive
        self._numbers: dict[str, int] = {}
        self._attempts: dict[str, int] = {}
        self._lock = threading.Lock()

    def __call__(self, request: llm.Request) -> llm.Reply:
        prompt = llm.prompt_text(request) + "\x00" + str(len(request.messages))
        aimed = self.select is None or self.select(request)
        number = attempt = 0
        with self._lock:
            self.requests.append(request)
            if aimed:
                number = self._numbers.setdefault(prompt, len(self._numbers) + 1)
                attempt = self._attempts[prompt] = self._attempts.get(prompt, 0) + 1
        fault = self.scenario.fault(number, attempt, self.target) if aimed else None
        if fault is not None:
            with self._lock:
                self.faulted.append((number, attempt))
                self._faulted_requests.add(id(request))
            raise fault
        text = self.base(request)
        with self._lock:
            if id(request) in self._faulted_requests:  # ``LLM._send`` retries the same Request object
                self.recovered.append((number, attempt))
            self.successes += 1
            cost = self.scenario.cost(self.successes, self.first_unpriced)
        usage = UsageRecord(prompt_tokens=10, completion_tokens=5, total_tokens=15, cost_usd=cost,
                            model=request.model, provider=request.provider)
        if self.make_reply is not None:
            return self.make_reply(request, text, usage)
        return llm.Reply(text=text, usage=usage, finish_reason="stop")
