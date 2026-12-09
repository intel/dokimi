# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Numeric inputs shared by the score and regression gates."""

from __future__ import annotations

import math
from typing import Any

from dokimi.files import InputError


def below_floor(value: Any, floor: Any) -> bool:
    """Whether ``value`` is under a measurement ``floor``; a NaN floor is above every value.

    ``value < nan`` is False, so a guard written as ``share < floor`` never fires for a NaN floor and the
    check it guards is judged on a share it should have reported as not measured.
    """
    return bool(value < floor or math.isnan(floor))


def as_number(value: Any, where: str, *, finite: bool = False) -> float:
    """Convert a numeric value or string to float. InputError names the field on refusal."""
    if isinstance(value, bool):
        raise InputError(f"{where} must be a number, got {value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise InputError(f"{where} must be a number, got {value!r}") from None
    if finite and not math.isfinite(number):
        raise InputError(f"{where} must be a finite number, got {value!r}")
    return number
