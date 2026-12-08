# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""compile_user_regex: each refusal of re.compile is a ValueError, at every site that compiles user text."""

import pytest

from dokimi.repos.l0.branches import _filter_regex
from dokimi.user_regex import compile_user_regex


@pytest.mark.parametrize("text", ["bazel(", "[a-", "a{999999999999}", "(" * 2000 + ")" * 2000])
def test_each_refusal_of_re_compile_is_a_value_error(text):
    with pytest.raises(ValueError):
        compile_user_regex(text)


def test_a_valid_pattern_compiles_to_the_same_pattern():
    assert compile_user_regex(r"\bbazel\b").pattern == r"\bbazel\b"


@pytest.mark.parametrize("pattern", [
    "a{999999999999}",
    "(" * 3000 + ")" * 3000,
    "[" * 2000,
    "?" * 5000,
    "*" * 5000 + "[a-z]+",
    "**" * 3000,
    "a{2}b",
    "release/[0-9]+.x",
])
def test_a_branch_filter_that_overflows_or_nests_is_parsed_not_raised(pattern):  # test-quality: ok must-not-raise smoke test
    """The filter compiles one character or one validated class per atom, so no text a workflow holds makes it raise.
    A guard: the site does not raise on these inputs with or without the helper."""
    assert isinstance(_filter_regex(pattern).pattern, str)


def test_a_branch_filter_still_matches_the_branches_it_names():
    assert _filter_regex("release/*").match("release/1.x")
    assert not _filter_regex("release/*").match("release/1/x")
