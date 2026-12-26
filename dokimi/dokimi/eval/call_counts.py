# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The model calls a run lost and kept, read off what it recorded (docs/quickstart.md, "Exit codes")."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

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


def judge_calls(evaluations: Sequence[Mapping[str, Any]]) -> Calls:
    """The judge calls of a judged run: one per answer the judge was asked about, lost when it gave no score.

    ``evaluations`` are :meth:`~dokimi.eval.arm_runner.ArmRunner.judge`'s: only a score the judge was asked for
    says what context it saw (``judge_context_source``); an errored or empty answer's cell does not."""
    scores = [score for row in evaluations for score in row["scores"].values()
              if score and "judge_context_source" in score]
    lost = sum(score.get("aggregate") is None for score in scores)
    return Calls(lost, len(scores) - lost)


def run_calls(outputs: Iterable[Mapping[str, Any]]) -> Calls:
    """The answer and judge calls of ``arms.v1`` outputs: one per rep or matrix cell."""
    counts = []
    for output in outputs:
        counts.append(answer_calls(output["answers"]))
        if "evaluations" in output:
            counts.append(judge_calls(output["evaluations"]))
    return total(counts)
