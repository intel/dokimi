# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Of several copies of a ``pytest --pyargs`` module, one in ``src/`` is at an import root, so it is named before a nearer copy
(``adapters._pytest_module``: the nearest of those at an import root, else of all; #2218)."""

from __future__ import annotations

from dokimi.repos.l0 import adapters
from dokimi.repos.l0.core import Scan
from dokimi.repos.source import WorkTree


def test_a_copy_in_src_is_named_before_a_nearer_copy_deeper_in_the_tree(tmp_path):
    for rel, text in {"b/AGENTS.md": "```bash\npytest --pyargs pkg.test_k\n```\n", "src/pkg/test_k.py": "", "b/y/pkg/test_k.py": ""}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    scan = Scan(WorkTree(tmp_path), frozenset(adapters.ADAPTERS))
    scan.check_file("b/AGENTS.md")
    assert [(c.status, c.why, c.match) for c in scan.claims if c.kind == "pytest_module"] == [("ok", "src/pkg/test_k.py", "src/pkg/test_k.py")]
