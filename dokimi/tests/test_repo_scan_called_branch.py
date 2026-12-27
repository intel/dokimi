# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2208: a claim the line calls a branch is ``unresolved``, not ``ok_suffix`` on a directory of its name, once no branch rule names it.

Contract: repo-evaluation-contract.md, section 8, the branch paragraph ("unless the line calls it a branch").
"""

from __future__ import annotations

from functools import partial

import pytest

from dokimi.repos.l0.core import Scan
from dokimi.repos.l0.markdown import split
from dokimi.repos.l0.next_to import called_branches, placed
from dokimi.repos.source import WorkTree
from tests.growth_timing import GROWTH_LIMIT, growth
from tests.scan_toml_helpers import scan, write_tree

HOOK = ("repos:\n  - repo: https://github.com/pre-commit/pre-commit-hooks\n    rev: v6.0.0\n    hooks:\n"
        "      - id: no-commit-to-branch\n        args: [--branch, main{args}]\n")
CONFIG = ".pre-commit-config.yaml"
CALLED = "the line calls it a branch, and no branch the repository configures has that name; as a path it is "
SUFFIX = "below a directory the text does not name; 1 match(es), e.g. "
NOTES = {"docs/release/notes.md": "# Notes\n", CONFIG: HOOK.format(args="")}


def _paths(capsys, tmp_path, line: str, files: dict[str, str], *flags: str) -> tuple[int, list[tuple[str, str, str]]]:
    """The exit code of a gated scan of ``line`` in ``AGENTS.md``, and ``(claim, status, why)`` of each path claim."""
    root = write_tree(tmp_path / "r", {"AGENTS.md": line + "\n", **files})
    code, doc = scan(capsys, root, None, "--fail-on", "fail", *flags)
    return code, [(c["claim"], c["status"], c["why"]) for c in doc["data"]["claims"] if c["kind"] == "path"]


def test_dropping_the_hooks_pattern_fails_the_baseline_beside_a_directory_of_that_name(tmp_path, capsys):
    """The two commits of the issue."""
    line, base = "- Work on a branch: on `main` or a `release/*` branch, `pre-commit run` fails.", str(tmp_path / "base.json")
    reason = f"branch pattern of no-commit-to-branch ({CONFIG}:6)"
    hooked = {**NOTES, CONFIG: HOOK.format(args=", --pattern, release/.*")}
    assert _paths(capsys, tmp_path, line, hooked, "--out", base) == (0, [("release/*", "ok", reason)])

    gone = CALLED + SUFFIX + "docs/release/notes.md"
    assert _paths(capsys, tmp_path, line, NOTES) == (0, [("release/*", "unresolved", gone)])
    assert _paths(capsys, tmp_path, line, NOTES, "--baseline", base) == (
        1, [("release/*", "fail_regressed", f"resolved at the baseline ({reason}), resolves nowhere now; {gone}")])


@pytest.mark.parametrize(("line", "files", "statuses"), [
    ("Fix the `release/*` branches.", {}, ["unresolved"]),
    ("Fix the `release/*` and `hotfix/*` branches.", {"docs/hotfix/a.md": ""}, ["unresolved", "unresolved"]),
    ("Fix the `release/1.0` branch.", {"docs/release/1.0/a.md": ""}, ["unresolved"]),
    ("Fix a `release/{1.0,2.0}` branch.", {"docs/release/1.0/a": "", "docs/release/2.0/a": ""}, ["unresolved"]),
    # a configuration file's name: the reason is no `tried ...`, which would make it `fail`
    ("Fix the `release/x.yml` branch.", {"docs/release/x.yml": ""}, ["unresolved"]),
    ("Fix the `release/*` files.", {}, ["ok_suffix"]),
    ("On the branch `release/*`, stop.", {}, ["ok_suffix"]),
    ("Take the `release/*` files on a `release/*` branch.", {}, ["ok_suffix", "unresolved"]),
    ("On a `release/*` branch, take the `release/*` files.", {}, ["unresolved", "ok_suffix"]),  # one scan: nothing is left of the first claim
    # a first directory at the root makes it a path, whatever the line calls it
    ("Fix a `docs/*` branch.", {}, ["ok"]),
    ("Fix the `tools/old/x` branch.", {"tools/keep/a": "", "pkg/tools/old/x": ""}, ["ok_suffix"]),
    ("Fix the `docs/gone.md` branch.", {}, ["fail"]),
    ("Fix the `release/x.yml` branch.", {}, ["fail"]),  # no suffix match: the reason stays `tried ...`
    ("- **release/notes.md** - the notes of a branch", {}, ["ok_suffix"]),
], ids=["plural", "list", "name", "brace", "config-file-name", "no-word", "word-before", "second-only", "first-only",
        "root-directory", "root-directory-suffix", "fail-stays", "config-file-name-nowhere", "bold-name"])
def test_only_a_suffix_match_the_line_calls_a_branch_is_unresolved(tmp_path, capsys, line, files, statuses):
    assert [status for _, status, _ in _paths(capsys, tmp_path, line, {**NOTES, **files})[1]] == statuses


def test_the_reason_names_a_hook_file_that_was_not_read_and_the_claim_keeps_no_match(tmp_path):
    found = Scan(WorkTree(write_tree(tmp_path, {**NOTES, CONFIG: HOOK.format(args="") + "\0"})), frozenset())
    status, why = found.resolve_path("AGENTS.md", "release/*", branch=True) or ("", "")
    assert status == "unresolved" and why.startswith(CALLED + SUFFIX + f"docs/release/notes.md; {CONFIG} was not read (")
    assert (found.glob_hit, found.glob_files) == ("", [])
    assert found.resolve_path("AGENTS.md", "release/notes.md", branch=True) and found.matched == ""


# ---------- which spans the line calls a branch ----------
@pytest.mark.parametrize(("text", "called"), [
    ("a `a/x` branch", [0]), ("the `a/x` Branches", [0]), ("the `a/x`\nbranch", [0]), ("`a/x`, `b/x`, or `c/x` branches", [0, 1, 2]),
    ("a `a/x` branch-specific fix", []), ("a `a/x` branching", []), ("| `a/x` | branch |", []), ("the `a/x` old branch", []),
    ("`a/x` and `a/x` twice, then the `a/x` branch", [2]),
    # the first `a/x` is part of a path-notation example, which gives no span
    ("For example, `a/x` would be written as `b/a/x`; use the `a/x` branch", [0]),
    ("On the `a/x` branch, for example, `a/x` would be written as `b/a/x`", [0]),
    ("For example, `a/x` would be written as `b/a/x`; take the `a/x` file on the `a/x` branch", [1]),
    ("For example, `a/x` would be written as `b/a/x`; e.g. `a/x` could be written as `c/a/x`; use the `a/x` branch", [0]),
    ("Set ` b, e.g. `a/x` could be written as `b/a/x` c ` branch", []),  # without the example its two ends read as one span, which no text holds
    ("Take <!-- for example, `a/x` would be written as `b/a/x` --> the `a/x` file on the `a/x` branch", [1]),
    ("- **a/x.sh** - the script, not the `b/x` branch", [1]),
    ("- **a/x.sh** - `a/x.sh` branch", []),  # a code span that repeats the bold name is no span of its own
])
def test_which_spans_the_line_calls_a_branch(text, called):
    pieces = split(text + "\n")
    assert sorted(called_branches(pieces, placed(pieces))) == called


@pytest.mark.parametrize("shape", [
    lambda k: "`a/x` " * k + "branch", lambda k: "`a/x`, " * k + "end", lambda k: "`a/x`" + " " * k + "end", lambda k: "`a/x` branch " * k,
], ids=["one-text", "list", "blanks", "words"])
def test_finding_the_branches_is_linear(shape):
    def run(pieces) -> None:
        called_branches(pieces, placed(pieces))

    ratio, _ = growth(lambda k: partial(run, split(shape(k) + "\n")), 500)
    assert ratio < GROWTH_LIMIT
