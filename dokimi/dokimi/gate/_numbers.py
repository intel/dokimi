# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Numeric inputs shared by the score and regression gates."""

from __future__ import annotations

import math
from typing import Any

from dokimi.files import InputError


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
