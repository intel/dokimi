# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Trace graph regressions for shell command classification."""

import pytest

from dokimi.repos.trace_path import command_labels


@pytest.mark.parametrize(("text", "label"), [
    ("make -C test", "build"),
    ("make -Csrc -f Makefile.test check", "test"),
    ("make -j test", "test"),
    ("make -j4 test", "test"),
    ("make --directory test", "build"),
    ("make --directory src test", "test"),
    ("make all test", "test"),
])
def test_make_distinguishes_goals_from_option_values(text, label):
    assert command_labels(text) == [label]
