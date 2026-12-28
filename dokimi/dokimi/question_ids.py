# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Rows of a result or question file that a reader keyed by question id would keep as one.

``docs/benchmarking-and-comparison.md`` ("Two rows with one question id") states the rule its callers follow.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, NamedTuple

from dokimi.files import InputError


def id_text(qid: Any) -> str:
    """The text two ids are compared by: a whole-number float reads as its integer, so ``1.0``, ``1`` and ``"1"`` are one."""
    return str(int(qid) if isinstance(qid, float) and qid.is_integer() else qid)


def rows_of(ids: Iterable[Any], qid: str) -> str:
    """The indexes of the *ids* that are *qid*, for a message: ``0, 2``."""
    return ", ".join(str(index) for index, value in enumerate(ids) if id_text(value) == qid)


class Repeat(NamedTuple):
    """An id that two or more rows hold in one slot."""

    qid: str
    slot: str  # "arm 'skill'", or "" for a reader that keeps one whole row per id
    rows: tuple[int, ...]

    def __str__(self) -> str:
        held = f" for {self.slot}" if self.slot else ""
        return f"question id {self.qid!r} is repeated{held} in rows {', '.join(map(str, self.rows))}"


def repeats(rows: Iterable[tuple[int, Any, Iterable[str]]]) -> list[Repeat]:
    """The repeats among ``(row index, question id, slots the row fills)``, in the order each was first seen."""
    held: dict[tuple[str, str], list[int]] = {}
    for index, qid, slots in rows:
        for slot in slots:
            held.setdefault((id_text(qid), slot), []).append(index)
    return [Repeat(qid, slot, tuple(at)) for (qid, slot), at in held.items() if len(at) > 1]


def refuse_repeats(rows: Iterable[tuple[int, Any, Iterable[str]]], *, where: str, hint: str = "") -> None:
    """:class:`InputError` for the first repeat of :func:`repeats`; ``where`` names the flag and the file."""
    if found := repeats(rows):
        raise InputError(f"{where}: {found[0]}; only one would be kept{hint}")
