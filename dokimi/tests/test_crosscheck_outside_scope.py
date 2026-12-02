# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Two reported inputs in code this PR does not change: a self-linking `docs`, and the work done inside `_subcommand`."""

from __future__ import annotations

import sys

import pytest

from dokimi.repos.environment import risks as R
from dokimi.runner.spec import select_docs
from tests.growth_timing import GROWTH_LIMIT, growth


def _resolve_raises_on_loop(version: tuple[int, ...]) -> bool:
    """`Path.resolve()` raises RuntimeError on a symlink loop up to Python 3.12; 3.13 stopped raising."""
    return version < (3, 13)


def test_symlink_loop_xfail_covers_3_11_and_3_12_not_3_13():
    assert _resolve_raises_on_loop((3, 11)) and _resolve_raises_on_loop((3, 12))
    assert not _resolve_raises_on_loop((3, 13))


@pytest.mark.xfail(
    _resolve_raises_on_loop(sys.version_info[:2]),
    raises=RuntimeError,
    strict=True,
    reason="Path.resolve() raises RuntimeError on a symlink loop up to Python 3.12; select_docs is not changed here",
)
def test_select_docs_of_a_docs_link_to_itself_is_a_selection_error(tmp_path):
    """`docs` a symlink to itself: the min_docs refusal is a ValueError, not a RuntimeError from `resolve()`."""
    (tmp_path / "docs").symlink_to(tmp_path / "docs")
    with pytest.raises(ValueError, match="min_docs"):
        select_docs(tmp_path, {"include": ["docs/**/*.md"], "exclude": [], "min_docs": 1})


def test_subcommand_time_of_many_options_is_linear():
    """The time of `_subcommand` itself, not the count of words it is handed, grows about 16x from n to 16n options."""
    ratio, found = growth(lambda k: (lambda words=["-npm"] * k + ["install"]: R._subcommand("npm", words)), 2_000)
    assert found == "install"
    assert ratio < GROWTH_LIMIT
