# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The one verdict every gate in ``dokimi.gate`` returns.

A gate evaluates a list of :class:`Check` and returns one :class:`Verdict`. A check records what it
measured (``value``) against what it allowed (``threshold``), whether it passed, and how a failure is read:

* ``severity``: ``"fail"`` blocks (a failed fail-severity check makes the verdict ``blocking``), ``"warn"``
  is reported, ``"info"`` is an observation. The soft score gate is ``"fail"`` too: it is report-only
  because its caller reads ``passed`` and does not act on ``blocking``. So is a CRITICAL regression:
  ``compare`` reports its ``level``.
* ``measured``: False when the artifact did not carry the check's input. The check is listed in
  ``Verdict.not_measured``, and its ``passed`` is the gate's default reading of the missing input, not a measurement.
* ``level``: the graded outcome of a gate that grades rather than pass or fail (regression: OK, WARN, CRITICAL).
* ``basis``: what ``value`` is a share of, for a check whose figure depends on it; ``None`` otherwise.

``Verdict.status`` is the vocabulary every gate renders: ``DISABLED``, ``FAIL``, ``WARN``, ``PASS`` or
``NOT MEASURED``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Literal

from dokimi.utils import InputError

Severity = Literal["info", "warn", "fail"]
Level = Literal["OK", "WARN", "CRITICAL"]


@dataclass
class Check:
    """One check against one artifact."""

    name: str
    passed: bool
    value: Any = None
    threshold: Any = None
    message: str = ""
    severity: Severity = "warn"
    measured: bool = True
    basis: str | None = None
    level: Level | None = None

    def as_dict(self) -> dict:
        """Serializable form (what the scorecard carries). ``basis`` appears only when it is set."""
        row = {
            "name": self.name,
            "measured": self.measured,
            "passed": self.passed,
            "value": self.value,
            "threshold": self.threshold,
            "message": self.message,
            "severity": self.severity,
        }
        if self.basis is not None:
            row["basis"] = self.basis
        return row


@dataclass
class Verdict:
    """All checks one gate ran over one artifact.

    ``enabled`` is False for a gate the spec switched off; it has no checks that could block. ``artifact_ref``
    and ``model`` name the ``(artifact, model)`` cell a novelty verdict describes.
    """

    checks: list[Check] = field(default_factory=list)
    enabled: bool = True
    artifact_ref: str = ""
    model: str = ""

    def check(self, name: str) -> Check | None:
        """The first check called ``name``, or ``None``."""
        return next((c for c in self.checks if c.name == name), None)

    def require(self, name: str) -> Check:
        """The first check called ``name``; ``KeyError`` when the gate did not run it."""
        found = self.check(name)
        if found is None:
            raise KeyError(name)
        return found

    @property
    def passed(self) -> bool:
        """Every check passed, and an enabled verdict measured at least one check: a verdict
        that measured nothing does not pass (its status is NOT MEASURED)."""
        return all(c.passed for c in self.checks) and (
            not self.enabled or any(c.measured for c in self.checks))

    @property
    def failures(self) -> list[Check]:
        """Fail-severity checks that did not pass."""
        return [c for c in self.checks if not c.passed and c.severity == "fail"]

    @property
    def blocking(self) -> bool:
        """A fail-severity check did not pass."""
        return bool(self.failures)

    @property
    def is_trusted(self) -> bool:
        """Nothing blocking."""
        return not self.blocking

    @property
    def warnings(self) -> list[Check]:
        """Warn-severity checks that did not pass."""
        return [c for c in self.checks if not c.passed and c.severity == "warn"]

    @property
    def notes(self) -> list[Check]:
        """Info-severity checks that did not pass: observations, not problems."""
        return [c for c in self.checks if not c.passed and c.severity == "info"]

    @property
    def not_measured(self) -> list[str]:
        """Checks whose input this run did not produce: they were not run on this artifact."""
        return [c.name for c in self.checks if not c.measured]

    @property
    def has_warnings(self) -> bool:
        """A warn-severity check did not pass: a regression graded WARN, or a warn check of any gate."""
        return bool(self.warnings)

    @property
    def has_critical(self) -> bool:
        """A fail-severity check did not pass: a regression graded CRITICAL, or a fail check of any gate."""
        return bool(self.failures)

    @property
    def status(self) -> str:
        """``DISABLED``, ``FAIL``, ``WARN``, ``PASS``, or ``NOT MEASURED`` when no check was measured:
        every check unmeasured, so ``PASS`` would be read off a run that measured nothing."""
        if not self.enabled:
            return "DISABLED"
        if self.blocking:
            return "FAIL"
        if self.warnings:
            return "WARN"
        return "PASS" if any(c.measured for c in self.checks) else "NOT MEASURED"

    def as_dict(self) -> dict:
        """Serializable form (the novelty scorecard's shape)."""
        return {
            "artifact_ref": self.artifact_ref,
            "model": self.model,
            "status": self.status,
            "blocking": self.blocking,
            "not_measured": self.not_measured,
            "checks": [c.as_dict() for c in self.checks],
        }


def as_number(value: Any, where: str, *, threshold: bool = False, allow_inf: bool = False) -> float:
    """``value`` as a float, or :class:`~dokimi.utils.InputError` naming ``where`` (the spec key or diff field).

    A non-numeric, null or boolean value is refused. A threshold (``threshold``) is also refused when NaN, since NaN
    compares false with everything and would pass a gate silently. An infinite threshold is refused unless
    ``allow_inf``, which accepts +inf only: a drop limit of +inf is one no drop reaches, so that grade is off,
    while -inf would grade every drop (a drop limit of -inf reads CRITICAL for any delta). A numeric string
    reads as its number, as ``float()`` always did.
    """
    if isinstance(value, bool):
        raise InputError(f"{where} must be a number, got {value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise InputError(f"{where} must be a number, got {value!r}") from None
    if threshold and math.isnan(number):
        raise InputError(f"{where} must be a number that is not NaN, got {value!r}")
    if threshold and math.isinf(number) and (not allow_inf or number < 0):
        allowed = "a finite number or +inf" if allow_inf else "a finite number"
        raise InputError(f"{where} must be {allowed}, got {value!r}")
    return number
