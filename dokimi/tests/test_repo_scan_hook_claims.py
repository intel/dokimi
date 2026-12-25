# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2086: a pre-commit hook the guidance names in prose is a ``precommit_hook`` claim, so removing the hook fails the scan.

Contract: repo-evaluation-contract.md, section 8, "A pre-commit hook the guidance names in prose is a `precommit_hook` claim".
"""

from __future__ import annotations

from pathlib import Path

import pytest

from dokimi.repos.l0 import ci_claims
from dokimi.repos.l0.core import Scan
from dokimi.repos.l0.markdown import split
from dokimi.repos.source import WorkTree
from tests import deep_yaml
from tests.scan_toml_helpers import scan, write_tree

CONFIG = ".pre-commit-config.yaml"
HEAD = "repos:\n  - repo: https://github.com/pre-commit/pre-commit-hooks\n    rev: v6.0.0\n    hooks:\n"
BOTH = HEAD + "      - id: no-commit-to-branch\n        args: [--branch, main]\n      - id: check-toml\n"
NEITHER = HEAD + "      - id: trailing-whitespace\n"
ISSUE = "# AGENTS.md\n\n- The `no-commit-to-branch` hook makes `pre-commit run` fail on `main`.\n- The `check-toml` hook checks the TOML files.\n"
GONE = "no hook with this id or alias"
MANIFEST = "schema: repo_manifest.v1\nid: toy\nsource: {url: https://example.invalid/toy}\nguidance: {instructions: all}\nbuild_systems: [%s]\n"

Claims = list[tuple[str, str, str]]


def _hooks(capsys, root: Path, *flags: str, toml: str | None = None) -> tuple[int, Claims]:
    """The exit code of a gated scan, and ``(claim, status, why)`` of each hook claim."""
    code, doc = scan(capsys, root, toml, "--fail-on", "fail", *flags)
    return code, [(c["claim"], c["status"], c["why"]) for c in doc["data"]["claims"] if c["kind"] == "precommit_hook"]


def test_a_removed_hook_fails_the_gate_against_the_baseline(tmp_path, capsys):
    root = write_tree(tmp_path / "r", {"AGENTS.md": ISSUE, CONFIG: BOTH})
    base = str(tmp_path / "base.json")
    assert _hooks(capsys, root, "--out", base) == (0, [("no-commit-to-branch", "ok", f"hook id in {CONFIG}:5"),
                                                       ("check-toml", "ok", f"hook id in {CONFIG}:7")])
    write_tree(root, {CONFIG: NEITHER})
    failed = [("no-commit-to-branch", "fail", GONE), ("check-toml", "fail", GONE)]
    assert _hooks(capsys, root, "--baseline", base) == (1, failed)
    assert _hooks(capsys, root) == (1, failed)


def test_a_removed_one_word_hook_regresses_against_the_baseline_only(tmp_path, capsys):
    root = write_tree(tmp_path / "r", {"AGENTS.md": "The `pylint` hook runs.\n", CONFIG: HEAD + "      - id: pylint\n"})
    base = str(tmp_path / "base.json")
    assert _hooks(capsys, root, "--out", base) == (0, [("pylint", "ok", f"hook id in {CONFIG}:5")])
    write_tree(root, {CONFIG: NEITHER})
    assert _hooks(capsys, root) == (0, [("pylint", "unresolved", f"{GONE}; one word may name a hook of another tool")])
    code, claims = _hooks(capsys, root, "--baseline", base)
    assert (code, [s for _, s, _ in claims]) == (1, ["fail_regressed"])


def test_the_ci_claims_of_a_file_hold_its_job_and_its_hook(tmp_path):
    """Section 8 of the contract: a job and a hook the guidance names are claims of the same file."""
    text = "The `gone-hook` hook, and the `lint` job.\n"
    root = write_tree(tmp_path, {".github/workflows/ci.yml": "jobs:\n  lint: {}\n", CONFIG: BOTH})
    found = Scan(WorkTree(root), frozenset({"pre-commit"}))
    ci_claims.check(found, "AGENTS.md", split(text))
    assert [(c.kind, c.claim, c.status) for c in found.claims] == [("job", "lint", "ok"), ("precommit_hook", "gone-hook", "fail")]


def test_an_ignore_entry_settles_a_failing_hook(tmp_path, capsys):
    root = write_tree(tmp_path / "r", {"AGENTS.md": "The `stop-gate` hook runs.\n", CONFIG: BOTH})
    toml = '[[ignore]]\npattern = "stop-*"\nkind = "precommit_hook"\nreason = "a hook of the agent"\n'
    code, claims = _hooks(capsys, root, toml=toml)
    assert (code, [s for _, s, _ in claims]) == (0, ["unresolved_ignored"])


@pytest.mark.parametrize(("text", "expected"), [
    ("the `lint-all` hook", [("lint-all", "ok", f"hook id in {CONFIG}:6")]),  # an alias
    ("hooks `check-toml`, `gone-hook`", [("check-toml", "ok", f"hook id in {CONFIG}:7"), ("gone-hook", "fail", GONE)]),
    ("the `pylint` and\n`check-toml` hooks run", [("pylint", "ok", f"hook id in {CONFIG}:5"), ("check-toml", "ok", f"hook id in {CONFIG}:7")]),
    ("the `commit-msg` hook, the `pre-push` hook", [("commit-msg", "ok", f"hook id in {CONFIG}:8")]),  # git's own, but an id here
    ("the `check-my_thing` hook, the `2to3_fix` hook", [("check-my_thing", "fail", GONE), ("2to3_fix", "fail", GONE)]),
    ("the `2to3` hook, the `3` hooks", [("2to3", "unresolved", f"{GONE}; one word may name a hook of another tool")]),
    # the command and the prose read the same facts
    ("`pre-commit run check-toml`", [("check-toml", "ok", f"hook id in {CONFIG}:7")]),
])
def test_what_a_hook_resolves_to(tmp_path, capsys, text, expected):
    config = "\nrepos:\n- repo: local\n  hooks:\n  - id: pylint\n    alias: lint-all\n  - {id: check-toml, name: gone-hook}\n  - id: commit-msg\n  - 7\n  - id: 8\n"
    root = write_tree(tmp_path / "r", {"AGENTS.md": text + "\n", CONFIG: config})
    assert _hooks(capsys, root)[1] == expected


@pytest.mark.parametrize("text", [
    "the `pre-commit` hook, the `pre-commit-hooks` hooks and the `pre-commit-config` hook",
    "the `commit-msg` hook, the `pre-push` hook, the `prepare-commit-msg` hook, the `update` hook",
    "the `pytest_configure` hook",  # an identifier claim already
    "the `Stop` hook, the `.husky/x-y` hook, the `npm run x-y` hook, the `x--y` hook",
    "`meson-python` builds each hook, and builds `mkl-devel` from source; the hook in `x-y`",
    "fail the `changelog-fragment-names` pre-commit hook",
])
def test_a_span_that_names_no_hook_is_no_claim(tmp_path, capsys, text):
    root = write_tree(tmp_path / "r", {"AGENTS.md": text + "\n", CONFIG: BOTH})
    assert _hooks(capsys, root)[1] == []


@pytest.mark.parametrize("config", ["repos: 2026-99-99\n", deep_yaml.OPEN, "- not\n- a mapping\n", ""], ids=["bad-date", "deep", "list", "empty"])
def test_a_config_with_no_readable_hook_fails_both_forms(tmp_path, capsys, config):
    root = write_tree(tmp_path / "r", {"AGENTS.md": "The `check-toml` hook: `pre-commit run check-toml`\n", CONFIG: config})
    assert _hooks(capsys, root) == (1, [("check-toml", "fail", GONE)] * 2)


@pytest.mark.parametrize(("text", "hook"), [
    ("`pre-commit run check-toml`", "check-toml"),
    ("the `check-toml` hook", "check-toml"),
    ("the `pylint` hook", "pylint"),  # one word: the reason is the file, not another tool
    ("`pre-commit run commit-msg`, not the `commit-msg` hook", "commit-msg"),  # git's own: a claim in the command only
])
def test_a_config_that_was_not_read_fails_no_hook(tmp_path, capsys, text, hook):
    config = HEAD + "".join(f"      - id: {h}\n" for h in ("check-toml", "pylint", "commit-msg"))
    root = write_tree(tmp_path / "r", {"AGENTS.md": text + "\n", CONFIG: config + "# \0\n"})
    assert _hooks(capsys, root) == (0, [(hook, "unresolved", f"{CONFIG} was not read (binary (a NUL byte))")])


def test_a_config_that_is_no_longer_read_regresses_against_the_baseline(tmp_path, capsys):
    root = write_tree(tmp_path / "r", {"AGENTS.md": ISSUE, CONFIG: BOTH})
    base = str(tmp_path / "base.json")
    assert _hooks(capsys, root, "--out", base)[0] == 0
    write_tree(root, {CONFIG: BOTH + "# \0\n"})
    code, claims = _hooks(capsys, root, "--baseline", base)
    assert (code, [s for _, s, _ in claims]) == (1, ["fail_regressed"] * 2)


def test_the_manifest_decides_whether_a_prose_hook_is_checked(tmp_path, capsys):
    root = write_tree(tmp_path / "r", {"AGENTS.md": "The `check-toml` hook runs.\n", ".github/dokimi/repo.yaml": MANIFEST % "pre-commit"})
    flags = ("--manifest", ".github/dokimi/repo.yaml")
    assert _hooks(capsys, root, *flags) == (1, [("check-toml", "fail", f"the repository has no {CONFIG}")])
    write_tree(root, {".github/dokimi/repo.yaml": MANIFEST % "make", CONFIG: BOTH})
    doc = scan(capsys, root, None, *flags)[1]["data"]
    assert (doc["claims"], doc.get("adapters_off")) == ([], None)
