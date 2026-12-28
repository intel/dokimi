# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The regex a glob claim of ``repo scan`` is matched with (``glob_regex``): ``**/`` spans zero or more directories."""

from __future__ import annotations

import pytest

from dokimi.repos.l0.glob_claims import glob_regex


@pytest.mark.parametrize(("path", "matched"), [
    ("src/k.hpp", True),
    ("src/a/k.hpp", True),
    ("src/a/b/k.hpp", True),
    ("src/ak.hpp", False),
], ids=["no-directory", "one-directory", "two-directories", "not-part-of-a-name"])
def test_a_double_star_directory_spans_zero_or_more_whole_directories(path, matched):
    assert bool(glob_regex("src/**/k.hpp").match(path)) is matched
