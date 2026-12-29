# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Work performed at the sign-flip enumeration boundary."""

from unittest.mock import patch

import pytest

from dokimi.eval import sign_flip


@pytest.mark.parametrize(("spread", "exact_calls"), [(40, 0), (41, 1)])
def test_shift_enumeration_at_spread_boundary(spread, exact_calls):
    # At the largest enumerated sample, reserve per-pattern integer sums for wide spreads.
    deltas = [1.0] + [2.0**-spread] * (sign_flip.EXACT_MAX - 1)
    widths = sign_flip.tie_widths(deltas, len(deltas))
    test = sign_flip.ShiftTest(deltas, eps=widths)
    with patch.object(sign_flip, "_enumerated_p", wraps=sign_flip._enumerated_p) as exact:
        # Only the all-positive pattern and its mirror reach the observed sum.
        assert test.p(0.0) == 2 / 2 ** len(deltas)
        assert exact.call_count == exact_calls
