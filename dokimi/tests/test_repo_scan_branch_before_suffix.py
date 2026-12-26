# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2087: a branch name or pattern the repository configures is read as the branch before a suffix match on a directory of its name.

Contract: repo-evaluation-contract.md, section 8, the branch paragraph ("A path or glob the rules above leave `unresolved`
or `ok_suffix`"). These cases call ``resolve_path`` with no line, so an `ok_suffix` no branch rule names stays one; for a line that
calls the claim a branch, see ``test_repo_scan_called_branch.py`` (#2208).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from dokimi.repos.l0.core import Scan
from dokimi.repos.source import WorkTree

HOOK = ("repos:\n  - repo: https://github.com/pre-commit/pre-commit-hooks\n    rev: v6.0.0\n    hooks:\n"
        "      - id: no-commit-to-branch\n        args: [--branch, main, {args}]\n")
SUFFIX = "below a directory the text does not name; "


def _resolve(tmp_path: Path, claim: str, files: dict[str, str], guide: str = "AGENTS.md") -> tuple[tuple[str, str] | None, str]:
    """The verdict of ``claim`` in ``guide`` (``- Work on a branch: on `main` or a `<claim>` branch``), and its match."""
    for rel, text in {guide: f"- Work on a branch: on `main` or a `{claim}` branch.\n", **files}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    scan = Scan(WorkTree(tmp_path), frozenset())
    return scan.resolve_path(guide, claim), scan.matched


@pytest.mark.parametrize(("claim", "files", "why"), [
    # the reproduction of #2087: `docs/release/` is no root directory, so the hook's pattern names the claim
    ("release/*", {".pre-commit-config.yaml": HOOK.format(args="--pattern, release/.*"), "docs/release/notes.md": "# Notes\n"},
     "branch pattern of no-commit-to-branch (.pre-commit-config.yaml:6)"),
    # a plain name that ends a directory of the tree (the suffix match of a path that is no glob)
    ("release/1.0", {".pre-commit-config.yaml": HOOK.format(args="--branch, release/1.0"), "docs/release/1.0/notes.md": ""},
     "branch of no-commit-to-branch (.pre-commit-config.yaml:6)"),
])
def test_a_configured_branch_is_ok_though_a_directory_below_the_root_has_its_name(tmp_path, claim, files, why):
    verdict, match = _resolve(tmp_path, claim, files)
    assert verdict == ("ok", why)
    assert match == ""  # the directory of that name is not what the claim names


@pytest.mark.parametrize(("claim", "files", "why"), [
    # no branch rule names `feature/*`; a hook file the scan cannot read adds no note to a suffix match
    ("feature/*", {".pre-commit-config.yaml": HOOK.format(args="--pattern, release/.*") + "\0", "docs/feature/a.md": ""},
     SUFFIX + "1 match(es), e.g. docs/feature/a.md"),
    # `tools/` at the root makes `tools/old/x` a path, though the hook's pattern names it and `pkg/tools/old/x` ends it
    ("tools/old/x", {".pre-commit-config.yaml": HOOK.format(args="-p, 'tools/.*'"), "tools/keep/a": "", "pkg/tools/old/x": ""},
     SUFFIX + "1 match(es), e.g. pkg/tools/old/x"),
])
def test_a_suffix_match_no_branch_rule_takes_stays_ok_suffix(tmp_path, claim, files, why):
    assert _resolve(tmp_path, claim, files)[0] == ("ok_suffix", why)


def test_a_fail_at_a_base_stays_a_path_though_a_branch_pattern_names_it(tmp_path):
    """`sub/release/` is the nested guide's own directory, which no root directory guards: the `fail` found it there."""
    files = {".pre-commit-config.yaml": HOOK.format(args="--pattern, release/.*"), "sub/release/a": ""}
    assert _resolve(tmp_path, "release/gone", files, "sub/AGENTS.md")[0] == ("fail", "sub/release/ exists but sub/release/gone does not")
