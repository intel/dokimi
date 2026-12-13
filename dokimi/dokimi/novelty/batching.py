# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Batched model calls that never turn a lost batch into a default value.

Several novelty stages ask one model about many items per call (atoms to classify, atoms
to check for conflicts). A reply that does not parse — most often one cut off by an output
ceiling — used to become ``[]`` or ``continue``, and the items in that batch then read as
an answer: *not needed*, *no conflict*. :func:`ask_in_batches` splits a batch whose reply is unparseable or
unusable (:class:`UnusableReply`) in half and re-asks, as long as each half keeps ``min_size`` items, and returns the items
it still could not get an answer for, so the caller can exclude them and say so. A
transport failure or an empty reply is not split: re-asking smaller would only multiply
an outage, and a reasoning model that spent its ceiling before answering does so on half
a batch too.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Generic, TypeVar, cast

from .client import LLMClient, OutputTruncated, SpendCapReached, accepting, note_failed_call
from .routing_stop import is_run_wide, permanent_stop, stop_if_run_wide

T = TypeVar("T")


class UnusableReply(ValueError):
    """The reply parsed, but holds no row this stage can use: a shape check, not a parse error."""


def retry_wording(retried: int, unusable: int) -> tuple[str, str]:
    """The label and the advice for batches re-asked as halves, split by cause.

    Only a cut-off reply is cured by a higher ``--max-output-tokens``; one whose rows are all
    unusable is not, so the advice is given only for the rest.
    """
    cut = retried - unusable
    if not cut:
        label = "unusable"
    elif unusable:
        label = "unparseable or unusable"
    else:
        label = "unparseable"
    return label, ("; a higher --max-output-tokens avoids the extra calls" if cut else "")


def or_stop(call: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """``call(*args, **kwargs)``; a run-wide provider error raises its :func:`permanent_stop` instead.

    Any other error passes through unchanged, for the caller's per-item handling.
    """
    try:
        return call(*args, **kwargs)
    except Exception as exc:
        stop_if_run_wide(exc)
        raise


@dataclass
class BatchResult(Generic[T]):
    """What came back, and what did not.

    Attributes:
        answered: ``(chunk, parsed reply)`` pairs, in item order.
        failed: Items whose call failed, came back empty, or never parsed (including a
            chunk too small to split into two halves of ``min_size``).
        too_small: Items in an initial chunk below ``min_size`` (the remainder after
            cutting ``items`` into ``size`` chunks), which is never sent: a conflict
            check of one statement has no pair to look at. A split never produces one.
        retried_batches: Chunks whose reply did not parse, or had no usable row, and were
            split.
        unusable_retries: The subset of ``retried_batches`` whose reply parsed but failed
            ``check``.
        calls: Calls made, splits included.
        unusable: The items of ``failed`` whose reply parsed and had no usable row, as
            opposed to a call that failed.
        last_error: The last transport or parse error on an item that ended in ``failed``;
            an unusable reply is counted in ``unusable`` instead. Errors that a
            split recovered from are not recorded, so this never blames a cause that
            lost nothing.
        raised: One ``stage: Type: message`` per chunk whose call itself raised and was not
            recovered (:func:`~dokimi.novelty.client.note_failed_call`): not a reply that was
            empty, cut at the ceiling or did not parse, which ``last_error`` also holds.
        stop: Set when a run-wide provider error (:func:`~dokimi.novelty.routing_stop.is_run_wide`)
            ended the run at its first call that met it: ``reason`` ``permanent_error``. The
            chunks answered before it stay in ``answered``; the chunk that met it and those not
            yet asked are in ``failed``, with no ``last_error``. A caller raises it, as a cap stop is.
            A :class:`~dokimi.spend.SpendCapReached` met by a call is kept here the same way, so ``raised`` survives it.
    """

    answered: list[tuple[list[T], Any]] = field(default_factory=list)
    failed: list[T] = field(default_factory=list)
    unusable: list[T] = field(default_factory=list)
    too_small: list[T] = field(default_factory=list)
    retried_batches: int = 0
    unusable_retries: int = 0
    calls: int = 0
    last_error: str = ""
    raised: list[str] = field(default_factory=list)
    stop: SpendCapReached | None = None


def ask_in_batches(
    client: LLMClient,
    items: list[T],
    *,
    size: int,
    prompt: Callable[[list[T]], str],
    parse: Callable[[str], Any],
    system: str | None = None,
    min_size: int = 1,
    check: Callable[[list[T], Any], None] | None = None,
    stage: str = "batch call",
) -> BatchResult[T]:
    """Ask ``prompt(chunk)`` for chunks of ``items``; split a chunk whose reply won't parse or can't be used.

    Answers come back in item order: a split chunk's halves are re-asked in its place.
    ``parse`` must raise on a reply it cannot use (the JSON extractors in
    :mod:`dokimi.llm` raise ``ValueError``). ``check(chunk, rows)`` may raise
    :class:`UnusableReply` for a parsed reply with no row this chunk can use. Both run
    before the reply is answered, and they are the response-cache acceptance test, so a
    reply they reject is never stored or replayed. A chunk whose reply is rejected is split
    only if both halves keep ``min_size`` items; otherwise its items go to ``failed`` with
    the error. An initial chunk with fewer than ``min_size`` items is not sent; its items
    go to ``too_small``.
    """

    def read(chunk: list[T], reply: str) -> Any:
        rows = parse(reply)
        if check is not None:
            check(chunk, rows)
        return rows

    result: BatchResult[T] = BatchResult()
    pending = [items[i:i + size] for i in range(0, len(items), size)]
    while pending:
        chunk = pending.pop(0)
        if len(chunk) < min_size:
            result.too_small.extend(chunk)
            continue
        replied = empty = False
        try:
            result.calls += 1
            reply = client.text(
                prompt(chunk), system=system, accept=accepting(partial(read, chunk)),
            )
            if not reply.strip():
                empty = True
                raise ValueError("the model returned an empty reply")
            replied = True
            result.answered.append((chunk, read(chunk, reply)))
        except (Exception, SpendCapReached) as exc:  # noqa: BLE001 - re-asked in halves or recorded as the chunk's error
            stop = _stop_of(exc)
            if stop:  # a cap or an error every later call meets too: stop, the rest is unanswered
                result.stop = stop
                result.failed.extend(item for rest in [chunk, *pending] for item in rest)
                break
            half = len(chunk) // 2
            # A reply cut at the ceiling is re-asked smaller, like one that will not parse.
            if (replied or isinstance(exc, OutputTruncated)) and half >= max(min_size, 1):
                pending[:0] = [chunk[:half], chunk[half:]]
                result.retried_batches += 1
                result.unusable_retries += isinstance(exc, UnusableReply)
            else:
                result.failed.extend(chunk)
                if isinstance(exc, UnusableReply):
                    result.unusable.extend(chunk)
                else:
                    _record_error(result, cast(Exception, exc), stage, read_reply=replied or empty)
    return result


def _stop_of(exc: Exception | SpendCapReached) -> SpendCapReached | None:
    """The stop a call's error ends the run with: the cap itself, or a run-wide provider error as a permanent stop.

    Keeping a cap here, rather than letting it escape, leaves ``raised`` for the caller to copy first."""
    if isinstance(exc, SpendCapReached):
        return exc
    return permanent_stop(exc) if is_run_wide(exc) else None


def _record_error(result: BatchResult, exc: Exception, stage: str, *, read_reply: bool) -> None:
    """Keep the error of a chunk that ended in ``failed`` (an unusable reply is counted under its own cause).

    A call that raised, with no reply read from it, is also noted in ``raised``."""
    result.last_error = f"{type(exc).__name__}: {str(exc)[:120]}"
    if not read_reply:
        note_failed_call(result.raised, stage, exc)
