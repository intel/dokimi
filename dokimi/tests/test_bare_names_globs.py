# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2238: a bare name with a ``?`` under a directory item is a glob read in that directory.

Contract: repo-evaluation-contract.md, section 8, "A span with a `?` is a path claim when it has the shape of one otherwise".
"""

from __future__ import annotations

from dokimi.repos.l0.bare_names import under_verdict
from dokimi.repos.l0.core import Scan
from dokimi.repos.source import WorkTree


def test_a_bare_name_with_only_a_question_mark_is_matched_in_the_parent_directory(tmp_path):
    (tmp_path / "ci").mkdir()
    (tmp_path / "ci/lint1.yml").write_text("", encoding="utf-8")
    scan = Scan(WorkTree(tmp_path), frozenset())
    assert under_verdict(scan, "ci", "lint?.yml") == ("ok", "glob ci/lint?.yml -> e.g. ci/lint1.yml")
    assert scan.glob_files == ["ci/lint1.yml"]
