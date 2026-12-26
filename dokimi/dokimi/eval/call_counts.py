# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The model calls a run lost and kept, read off what it recorded (docs/quickstart.md, "Exit codes")."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from dokimi.caching import is_empty_reply

#: How the error of an answer cell starts when its model call was lost. ``prepare_failed`` (the doc source or the
#: arm's setup), ``session_unsupported`` and ``not_asked`` cells made no answer call.
_LOST_ANSWERS = ("generation_failed:", "agent_failed:", "empty_reply")


@dataclass(frozen=True)  # mutation-ok[flip-bool]: nothing assigns to a Calls, so no run can tell
class Calls:
    """Model calls that were lost, and those that gave a result."""

    lost: int = 0
    kept: int = 0

    def __add__(self, other: Calls) -> Calls:
        return Calls(self.lost + other.lost, self.kept + other.kept)


def total(counts: Iterable[Calls]) -> Calls:
    return sum(counts, Calls())


def answer_calls(records: Sequence[Mapping[str, Any]]) -> Calls:
    """The answer calls of an arms run's records: one per arm cell that asked the model."""
    cells = [cell for record in records for cell in record["arms"].values()]
    errors = [str(cell["error"]) for cell in cells if cell.get("error")]
    return Calls(sum(error.startswith(_LOST_ANSWERS) for error in errors), len(cells) - len(errors))


def judge_calls(records: Sequence[Mapping[str, Any]], evaluations: Sequence[Mapping[str, Any]]) -> Calls:
    """The judge calls of a judged run: one per answer the judge was asked about, lost when it gave no score.

    ``evaluations`` are :meth:`~dokimi.eval.arm_runner.ArmRunner.judge`'s, in the order of ``records``."""
    lost = kept = 0
    for record, row in zip(records, evaluations, strict=True):
        for arm, cell in record["arms"].items():
            if cell.get("error") or is_empty_reply(cell.get("answer")):
                continue  # never judged
            if (row["scores"].get(arm) or {}).get("aggregate") is None:
                lost += 1
            else:
                kept += 1
    return Calls(lost, kept)
