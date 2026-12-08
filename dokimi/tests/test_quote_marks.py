# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The block-quote markers of a Markdown line (#1672)."""

import pytest

from dokimi.quote_marks import strip_quote_marks


@pytest.mark.parametrize(("line", "depth", "want"), [
    ("> a", None, ("a", 1)),
    ("> > a", None, ("a", 2)),
    ("> > a", 1, ("> a", 1)),
    ("> a", 0, ("> a", 0)),
    (">>a", None, ("a", 2)),
    ("   >\tx", None, ("x", 1)),
    (">", None, ("", 1)),
    ("    > a", None, ("    > a", 0)),
    ("\t> a", None, ("\t> a", 0)),
    ("a > b", None, ("a > b", 0)),
    ("> a", 3, ("a", 1)),
])
def test_strip_quote_marks_strips_up_to_depth_markers_and_counts_them(line, depth, want):
    assert strip_quote_marks(line, depth) == want
