# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Score threshold gates: ``future.soft_gate`` and ``future.hard_gate`` in a benchmark spec.

Both compare the summary ``score`` against the gate's ``min_score``; they differ only in the
spec key and in what the caller does with a failure. The soft gate is report-only (the static
run records it in its snapshot). On a failed hard gate ``dokimi docs check --strict`` exits 1.
For malformed numeric inputs ``check_gate`` raises :class:`~dokimi.utils.InputError`.
"""

from __future__ import annotations

from typing import Literal

from dokimi.gate._numbers import as_number
from dokimi.gate.verdict import Check, Verdict

GateKind = Literal["soft", "hard"]


def read_score_gate(spec: dict, kind: GateKind) -> tuple[bool, float]:
    """Read the enabled flag and minimum score. An enabled gate requires a finite floor."""
    key = f"{kind}_gate"
    gate_cfg = spec.get("future", {}).get(key, {})
    enabled = bool(gate_cfg.get("enabled", False))
    floor = as_number(gate_cfg.get("min_score", 0.0), f"future.{key}.min_score", finite=enabled)
    return enabled, floor


def check_gate(summary: dict, spec: dict, kind: GateKind) -> Verdict:
    """Check ``summary["score"]`` against ``spec["future"]["<kind>_gate"]``.

    A missing section reads as disabled; ``min_score`` defaults to 0.0, the score to 0.0. The one check is
    named ``score``: its ``value`` is the score and its ``threshold`` the floor, also when the gate is disabled.
    A non-numeric ``min_score`` (or, on an enabled gate, a NaN or infinite one), or a non-numeric score, raises
    :class:`~dokimi.utils.InputError`.
    """
    enabled, min_score = read_score_gate(spec, kind)
    actual = as_number(summary.get("score", 0.0), "summary score")

    return Verdict(
        enabled=enabled,
        checks=[Check(
            name="score",
            passed=actual >= min_score if enabled else True,
            value=actual,
            threshold=min_score,
            message=f"score {actual:.4f} against the {kind} gate's floor {min_score:.4f}",
            severity="fail",
            measured="score" in summary,
        )],
    )
