# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""What a run's LLM calls cost: one accumulator of calls, tokens and dollars, and the cap on it.

Every cost total follows one rule (#229 P2-7). A call replayed from the response cache
(``DOKIMI_RESPONSE_CACHE``) was not paid for by this process: it is counted apart and adds no
tokens and no dollars. The dollar total is known only when every paid call has a price; one
call with no price, or one that returned no usage, makes it unknown, never the priced part.

The arms cost summary reads the answer's replay flag and keeps recorded tokens for comparisons
separately from paid usage.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
import math
from dataclasses import dataclass, field, fields, replace
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from dokimi.measure import as_float, is_number

if TYPE_CHECKING:
    from dokimi.metrics.usage import UsageRecord


@dataclass(kw_only=True)
class Spend:
    """Calls, tokens and dollars summed under the module's rule.

    ``calls`` counts every call, replayed ones included; the tokens and ``spent_usd`` are the
    paid calls' only. ``spent_usd`` is the priced calls' sum: :attr:`usd` is the total.
    """

    calls: int = 0
    replayed_calls: int = 0
    unpriced_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    spent_usd: float = 0.0

    @classmethod
    def of(cls, rows: Iterable[UsageRecord | None]) -> Spend:
        spend = cls()
        for row in rows:
            spend.add(row)
        return spend

    def add(self, usage: UsageRecord | None) -> None:
        """Count one usage row, of ``usage.n_calls`` calls; ``None`` is one call that returned no usage."""
        if usage is None:
            self.calls += 1
            self.unpriced_calls += 1
            return
        n = _count(usage.n_calls, missing=1)
        self.calls += n
        if usage.replayed:
            self.replayed_calls += n
            return
        cost = as_float(usage.cost_usd)
        # An invalid price must not lower the total or make a finite sum overflow.
        if cost is not None and (cost < 0 or not math.isfinite(self.spent_usd + cost)):
            cost = None
        # A row claiming more priced calls than it has must not offset another row's unpriced one.
        priced = 0 if cost is None else min(max(_count(usage.priced_calls), 0), n)
        self.unpriced_calls += n - priced
        self._add_cost(cost or 0.0)
        self.prompt_tokens += _count(usage.prompt_tokens)
        self.completion_tokens += _count(usage.completion_tokens)
        self.total_tokens += _count(usage.total_tokens)
        self.cache_read_tokens += _count(usage.cache_read_tokens)
        self.cache_write_tokens += _count(usage.cache_write_tokens)

    def _add_cost(self, cost: float) -> None:
        self.spent_usd += cost

    def add_call(self, usage: UsageRecord | None) -> None:
        """Count one call, whatever its row's ``n_calls`` says; ``None`` is a call that returned no usage."""
        if usage is not None:
            usage = replace(usage, n_calls=1, cost_known_calls=int(usage.cost_usd is not None))
        self.add(usage)

    def __add__(self, other: Spend) -> Spend:
        total = {f.name: getattr(self, f.name) + getattr(other, f.name) for f in fields(Spend)}
        if not math.isfinite(total["spent_usd"]):
            # The two dollar totals pass the float range together, so neither side's priced calls
            # has a known total: each becomes unpriced (a replayed call stays priced, at $0).
            paid_priced = sum(s.calls - s.replayed_calls - s.unpriced_calls for s in (self, other))
            total.update(spent_usd=0.0, unpriced_calls=total["unpriced_calls"] + paid_priced)
        return Spend(**total)

    @property
    def priced_calls(self) -> int:
        """The calls whose price is known; a replayed call is, at $0."""
        return self.calls - self.unpriced_calls

    @property
    def known_usd(self) -> float | None:
        """The priced calls' dollars, for a report that shows them with ``priced_calls``; ``None`` with none."""
        return round(self.spent_usd, 6) if self.priced_calls else None

    @property
    def usd(self) -> float | None:
        """The dollar total; ``None`` with no call, or with any paid call unpriced."""
        return round(self.spent_usd, 6) if self.calls and not self.unpriced_calls else None


def _count(value: Any, missing: int = 0) -> int:
    """A usage count as an int: a provider may send ``"12"`` (``_extract_usage`` copies it); what does not convert is ``missing``.

    A number that is not finite (``inf``, ``nan``) or is past the float range (``10 ** 400``) is ``missing``
    too: ``int(inf)`` raises ``OverflowError``, and a count past the float range is no measurement.
    """
    if is_number(value) and as_float(value) is None:
        return missing
    try:
        return int(value)
    except (TypeError, ValueError):
        return missing


class SpendCapReached(BaseException):
    """The run hit its ``--max-usd`` cap, or made a call whose price is unknown.

    A ``BaseException``, like ``KeyboardInterrupt``: the stages treat a failed call as a
    missing datum and catch ``Exception``, so an ``Exception`` here would be absorbed one
    call at a time and the run would carry on with every later call refused.

    ``reply`` is set when the refused call came back with a reply (a call with no price): that
    call was paid for, so the caller can still score the reply before it stops. ``truncated`` says
    the reply was also cut at the output ceiling: this stop is raised in place of :class:`OutputTruncated`.
    """

    reply: str | None = None
    truncated: bool = False
    #: With a judge panel: the verdicts of the judges graded before this stop, by model.
    panel_votes: dict[str, str] | None = None

    def __init__(self, message: str, *, reason: str = "spend_cap") -> None:
        super().__init__(message)
        # "spend_cap" for the limit; "no_price" for a call the cap cannot meter.
        self.reason = reason


@dataclass(kw_only=True, init=False)
class SpendCap(Spend):
    """One USD limit, one call limit, or both, shared by every client of one run.

    The USD limit is checked before each call, so the run can overshoot it by the calls already
    in flight (``--concurrency``). A call that comes back without a price stops a run with a USD
    limit: the cap cannot be enforced on spend it cannot see. A reply replayed from the response
    cache (``DOKIMI_RESPONSE_CACHE``) costs nothing now and counts as $0, so a stopped run
    resumed with the same cap spends only on the calls it had not made.

    The call limit (``--max-calls``) needs no price, so it works on a provider that reports none
    (a CLI login): each provider request takes its slot in :meth:`before_call`, under the lock, so
    calls in flight cannot overshoot it, and a retry takes a slot of its own. A client with a response
    cache looks the cache up first and takes a slot only for a request it sends (``reserve=False`` for
    the lookup), so a cache hit is never refused at a full cap. A transport that cannot tell a hit
    in advance reserves up front and gives the slot back in :meth:`record` when the reply was replayed.
    """

    limit_usd: float | None
    max_calls: int | None = None
    #: What the refusal suggests besides a higher ``--max-usd``: the leaf's own flags, if it has any.
    measure_less: str = "measure less"
    started_calls: int = field(default=0, init=False)
    #: List-price estimates for calls in flight and unresolved interrupted calls.
    _reserved_usd: Decimal = field(default=Decimal(0), init=False, repr=False)
    _spent_usd: Decimal = field(default=Decimal(0), init=False, repr=False)
    _reserved_unpriced_calls: int = field(default=0, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False, compare=False)

    def __init__(self, limit_usd: float | None, spent_usd: float = 0.0, calls: int = 0, *,
                 max_calls: int | None = None, measure_less: str = "measure less", **counts: int) -> None:
        # Positional as before the move to Spend: SpendCap(limit_usd, spent_usd, calls).
        super().__init__(spent_usd=spent_usd, calls=calls, **counts)
        self.limit_usd = limit_usd
        self.max_calls = max_calls
        self.measure_less = measure_less
        self.started_calls = calls
        self._reserved_usd = Decimal(0)
        self._spent_usd = Decimal(str(spent_usd))
        self._reserved_unpriced_calls = 0
        self._lock = threading.Lock()

    def _add_cost(self, cost: float) -> None:
        self._spent_usd = self._settled_usd() + Decimal(str(cost))
        self.spent_usd = float(self._spent_usd)

    def _settled_usd(self) -> Decimal:
        # Keep the float field available to callers, including callers who set it directly.
        return self._spent_usd if self.spent_usd == float(self._spent_usd) else Decimal(str(self.spent_usd))

    def restore_interrupted(self, reserve_usd: float | None) -> None:
        """Count an interrupted request, holding its estimate for the rest of this run."""
        with self._lock:
            self.add_call(None)
            self.started_calls += 1
            if reserve_usd is not None:
                self._reserved_usd += Decimal(str(reserve_usd))
                self._reserved_unpriced_calls += 1

    def before_call(self, model: str, *, reserve: bool = True, reserve_usd: float = 0.0) -> None:
        """Refuse a call the limits forbid; with ``reserve`` (the default) take its call slot too.

        ``reserve_usd`` is the call's list-price estimate: it is held from the USD limit until
        :meth:`record` (or :meth:`release_usd`) gives it back, so calls in flight cannot pass the cap
        together. ``reserve=False`` checks the USD limit only: for a call that may be answered from the
        response cache, whose provider requests (if any) reserve their slots one by one.
        """
        with self._lock:
            # An unpriced call stops every worker, not just the one whose call raised.
            if self.limit_usd is not None and self.unpriced_calls > self._reserved_unpriced_calls:
                raise SpendCapReached(
                    f"the run stopped on a call with no known price; not calling {model}. "
                    "Cap it with --max-calls, or drop --max-usd to run unmetered",
                    reason="no_price",
                )
            if self.limit_usd is not None and self.spent_usd >= self.limit_usd:
                raise SpendCapReached(
                    f"spend cap reached: ${self.spent_usd:.2f} of ${self.limit_usd:.2f} "
                    f"after {self.calls} calls (next call: {model}). "
                    f"Raise --max-usd, or {self.measure_less}"
                )
            if not reserve:
                return
            # Convert estimates before adding them so decimal-dollar equality stays admissible.
            estimate = Decimal(str(reserve_usd)) if reserve_usd > 0 and self.limit_usd is not None else Decimal(0)
            if (estimate or self._reserved_usd) and self.limit_usd is not None and (
                    self._settled_usd() + self._reserved_usd + estimate > Decimal(str(self.limit_usd))):
                raise SpendCapReached(
                    f"spend cap would be passed: ${self.spent_usd:.2f} spent and ${self.reserved_usd:.2f} "
                    f"in flight, plus about ${reserve_usd:.2f} for the next call ({model}), is over "
                    f"${self.limit_usd:.2f} (after {self.calls} calls). "
                    f"Raise --max-usd, or {self.measure_less}"
                )
            if self.max_calls is not None and self.started_calls >= self.max_calls:
                raise SpendCapReached(
                    f"call cap reached: {self.started_calls} of {self.max_calls} calls made "
                    f"(next call: {model}). Raise --max-calls, or measure less",
                    reason="call_cap",
                )
            self.started_calls += 1
            self._reserved_usd += estimate

    def record(self, usage: UsageRecord | None, model: str, *, reserved: bool = True,
               reserve_usd: float = 0.0) -> None:
        """Count a finished call; ``reserved`` says :meth:`before_call` took a slot for it up front, and
        ``reserve_usd`` gives back the estimate it held."""
        with self._lock:
            unpriced = self.unpriced_calls
            self._release_usd_locked(reserve_usd)
            self.add_call(usage)
            if reserved and usage is not None and usage.replayed:
                self.release_call()
            if self.limit_usd is not None and self.unpriced_calls > unpriced:
                raise SpendCapReached(
                    f"no price is known for {model}, so --max-usd cannot be enforced (--max-calls can); "
                    f"stopped after {self.calls} calls. Drop --max-usd to run unmetered",
                    reason="no_price",
                )


    @property
    def spent(self) -> bool:
        """The USD limit or the call limit is used up: no further call may start."""
        return ((self.limit_usd is not None and self.spent_usd >= self.limit_usd)
                or (self.max_calls is not None and self.started_calls >= self.max_calls))

    def release_call(self) -> None:
        """Give back a slot :meth:`before_call` took for a call that was not paid for (or not made)."""
        self.started_calls = max(self.started_calls - 1, 0)

    @property
    def reserved_usd(self) -> float:
        return float(self._reserved_usd)

    def release_usd(self, reserve_usd: float) -> None:
        """Give back the estimate :meth:`before_call` held for a call that raised before it was paid for."""
        with self._lock:
            self._release_usd_locked(reserve_usd)

    def _release_usd_locked(self, reserve_usd: float) -> None:
        if reserve_usd > 0 and self._reserved_usd:
            estimate = Decimal(str(reserve_usd))
            self._reserved_usd = self._reserved_usd - estimate if estimate < self._reserved_usd else Decimal(0)

