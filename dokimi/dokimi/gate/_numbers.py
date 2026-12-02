# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Numeric inputs shared by the score and regression gates."""

from __future__ import annotations

import math
from typing import Any

from dokimi.utils import InputError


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
