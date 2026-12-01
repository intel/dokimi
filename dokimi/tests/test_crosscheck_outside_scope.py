# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Two reported inputs in code this PR does not change: a self-linking `docs`, and the work done inside `_subcommand`."""

from __future__ import annotations

import pytest

from dokimi.repos.environment import risks as R
from dokimi.runner.spec import select_docs
from tests.growth_timing import GROWTH_LIMIT, growth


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
