# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""A path claim written as a local Action reference (``./dir/.github/actions/x``) a workflow or action step uses.

The verdicts come from ``dokimi.repos.l0.core`` (``Scan._submodule_or_action``) and ``dokimi.repos.l0.workflows``.
"""

from __future__ import annotations

from dokimi.repos.l0.workflows import github_own
from tests.test_repo_l0_cases import _CHECKOUT, _by_file, _scan

_LOCAL = "./source/.github/actions/x"
_LOCAL_USE = "jobs:\n  t:\n    steps:\n      - uses: " + _LOCAL + "\n"


def test_a_local_action_a_workflow_step_uses_is_ok(tmp_path):
    """https://github.com/intel/dokimi/issues/857: `./source/.github/actions/x` is what a checkout into `source/` makes."""
    agents = f"Use `{_LOCAL}`, `source/.github/actions/x` and the typo `./source/.github/actions/y`.\n"
    got = _by_file(_scan(tmp_path, agents, {".github/workflows/ci.yml": _LOCAL_USE}))
    assert got[("AGENTS.md", _LOCAL)] == ("ok", "used by .github/workflows/ci.yml")
    assert got[("AGENTS.md", "source/.github/actions/x")] == ("ok", "used by .github/workflows/ci.yml")
    assert got[("AGENTS.md", "./source/.github/actions/y")] == ("unresolved", "tried source/.github/actions/y")


def test_an_unprefixed_claim_spelled_with_extra_slashes_finds_the_local_use_of_its_normalized_path(tmp_path):
    got = _by_file(_scan(tmp_path, "Use `source/.github//actions/x` and `source//.github/actions/y`.\n",
                         {".github/workflows/ci.yml": _LOCAL_USE}))
    assert got[("AGENTS.md", "source/.github//actions/x")] == ("ok", "used by .github/workflows/ci.yml")
    assert got[("AGENTS.md", "source//.github/actions/y")][0] == "unresolved"


def test_a_local_action_no_workflow_uses_stays_unresolved(tmp_path):
    got = _by_file(_scan(tmp_path, f"Use `{_LOCAL}`.\n", {".github/workflows/ci.yml": _CHECKOUT}))
    assert got[("AGENTS.md", _LOCAL)] == ("unresolved", "tried source/.github/actions/x")


def test_a_local_action_a_composite_action_step_uses_is_ok(tmp_path):
    action = "runs:\n  using: composite\n  steps:\n    - uses: " + _LOCAL + "\n"
    got = _by_file(_scan(tmp_path, f"Use `{_LOCAL}`.\n", {".github/actions/setup/action.yml": action}))
    assert got[("AGENTS.md", _LOCAL)] == ("ok", "used by .github/actions/setup/action.yml")


def test_a_remote_use_is_no_use_of_a_local_claim_of_the_same_spelling(tmp_path):
    flow = "jobs:\n  t:\n    steps:\n      - uses: actions/checkout@v6\n"
    got = _by_file(_scan(tmp_path, "Use `./actions/checkout` and `actions/checkout`.\n", {".github/workflows/ci.yml": flow}))
    assert got[("AGENTS.md", "./actions/checkout")][0] == "unresolved"
    assert got[("AGENTS.md", "actions/checkout")] == ("ok", "used by .github/workflows/ci.yml")


def test_a_claim_spelled_with_extra_slashes_checks_the_parent_of_its_normalized_path(tmp_path):
    flow = "jobs:\n  t:\n    steps:\n      - uses: ./tools/gone\n"
    got = _by_file(_scan(tmp_path, "Use `./tools//gone` and `././tools/gone`.\n",
                         {".github/workflows/ci.yml": flow, "tools/keep": ""}))
    for claim in ("./tools//gone", "././tools/gone"):
        assert got[("AGENTS.md", claim)] == ("fail", "tools/ exists but tools/gone does not")


def test_an_unprefixed_claim_with_extra_slashes_checks_the_parent_of_its_normalized_path(tmp_path):
    flow = "jobs:\n  t:\n    steps:\n      - uses: ./tools/sub/gone\n"
    got = _by_file(_scan(tmp_path, "Use `tools/sub//gone` and `tools/sub//gone/`.\n",
                         {".github/workflows/ci.yml": flow, "tools/sub/keep": ""}))
    for claim in ("tools/sub//gone", "tools/sub//gone/"):
        assert got[("AGENTS.md", claim)] == ("fail", "tools/sub/ exists but tools/sub/gone does not")


def test_a_local_use_with_a_ref_below_a_root_directory_or_in_a_submodule_keeps_its_verdict(tmp_path):
    flow = ("jobs:\n  t:\n    steps:\n      - uses: ./source/.github/actions/x@v1\n      - uses: ./tools/gone\n"
            "      - uses: ./third/dep/act\n")
    got = _by_file(_scan(tmp_path, "Use `./source/.github/actions/x`, `./tools/gone` and `./third/dep/act`.\n",
                         {".github/workflows/ci.yml": flow, "tools/keep": "", "third/README": "",
                          ".gitmodules": '[submodule "d"]\n\tpath = third/dep\n'}))
    assert got[("AGENTS.md", _LOCAL)][0] == "unresolved"  # `@v1` makes it no local reference
    assert got[("AGENTS.md", "./tools/gone")] == ("fail", "tools/ exists but tools/gone does not")  # a path
    assert got[("AGENTS.md", "./third/dep/act")] == ("unresolved", "inside the submodule third/dep, "
                                                     "which this snapshot does not hold")


def test_a_path_below_github_actions_that_is_gone_still_fails(tmp_path):
    """Only `actions/<name>` reads as GitHub's Action: a three-part path or another owner is still checked as a path."""
    files = {".github/actions/setup/action.yml": "runs: {using: composite, steps: []}\n",
             ".github/AGENTS.md": "Edit `actions/setup/action.yml`, `actions/setup/gone.yml` and `actions/gone`.\n"}
    got = _by_file(_scan(tmp_path, "", files))
    assert got[(".github/AGENTS.md", "actions/setup/action.yml")][0] == "ok"
    assert got[(".github/AGENTS.md", "actions/setup/gone.yml")][0] == "fail"
    assert got[(".github/AGENTS.md", "actions/gone")][0] == "unresolved"


def test_actions_name_that_a_local_action_directory_holds_or_a_root_actions_directory_is_a_path(tmp_path):
    """`actions/<name>` reads as GitHub's Action only when no candidate holds it and no root `actions/` exists."""
    files = {".github/actions/setup/action.yml": "runs: {using: composite, steps: []}\n",
             ".github/AGENTS.md": "Run `actions/setup`.\n"}
    got = _by_file(_scan(tmp_path, "", files))
    assert got[(".github/AGENTS.md", "actions/setup")][0] == "ok"
    got = _by_file(_scan(tmp_path / "root", "Edit `actions/gone`.\n", {"actions/keep.py": ""}))
    assert got[("AGENTS.md", "actions/gone")] == ("fail", "actions/ exists but actions/gone does not")


def test_github_own_reads_only_actions_name_that_reads_as_an_action():
    why = "may name GitHub's own Action actions/cache, which no workflow here uses; x"
    assert github_own("actions/cache", True, "; x") == ("unresolved", why)
    assert github_own("actions/cache", False, "") is None  # a candidate holds it, or a root actions/ does
    assert github_own("owner/cache", True, "") is None
    assert github_own("actions/cache/sub", True, "") is None


def test_actions_name_a_workflow_configures_as_a_branch_is_ok(tmp_path):
    """A branch named `actions/<name>` in a workflow's branch filter is `ok`, not GitHub's unused Action."""
    wf = "on:\n  push:\n    branches: ['actions/update']\njobs:\n  t:\n    runs-on: x\n    steps:\n      - run: echo\n"
    files = {".github/workflows/ci.yml": wf, ".github/actions/x/action.yml": "runs: {using: composite, steps: []}\n",
             ".github/AGENTS.md": "Work on `actions/update`, not `actions/other`.\n"}
    got = _by_file(_scan(tmp_path, "Work on `actions/update`.\n", files))
    for where in ("AGENTS.md", ".github/AGENTS.md"):
        assert got[(where, "actions/update")] == ("ok", "branch filter of on.push (.github/workflows/ci.yml:3)")
    assert got[(".github/AGENTS.md", "actions/other")][0] == "unresolved"
