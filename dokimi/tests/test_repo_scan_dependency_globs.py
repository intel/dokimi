# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1742: a glob whose first part is a dependency ``pyproject.toml`` declares says so, as a path does, and
``dependencies = "ignore"`` settles it (docs/repo-evaluation-contract.md, the ``dependencies`` paragraph of the path claims)."""

from __future__ import annotations

import pytest

from tests.scan_toml_helpers import by_claim, scan, write_tree

PYPROJECT = '[project]\nname = "x"\ndependencies = ["numpy"]\n'
NOTE = "numpy is a dependency declared in pyproject.toml ([project].dependencies), so this is likely a path in that package"
DEP = {"name": "numpy", "source": "pyproject.toml", "table": "[project].dependencies"}
NONE = "matches nothing in the tree; a build may create it"
TREE = {"pyproject.toml": PYPROJECT, "pkg/a.py": "", "AGENTS.md": "- `numpy/random/*.py` and `numpy/random/`\n"}


def test_a_glob_and_a_path_of_a_declared_dependency_get_the_same_note_and_field(tmp_path, capsys):
    # contract: "a glob whose literal first part is a declared dependency (`numpy/random/*.py`) is noted too"
    claims = by_claim(scan(capsys, write_tree(tmp_path, TREE), None)[1]["data"])
    assert claims["numpy/random/*.py"]["status"] == claims["numpy/random/"]["status"] == "unresolved"
    assert claims["numpy/random/*.py"]["why"] == f"glob numpy/random/*.py {NONE}; {NOTE}"
    assert claims["numpy/random/"]["why"] == f"tried numpy/random; {NOTE}"
    assert claims["numpy/random/*.py"]["dependency"] == claims["numpy/random/"]["dependency"] == DEP


def test_the_ignore_policy_settles_the_glob_as_it_settles_the_path(tmp_path, capsys):
    # contract: "`dependencies = "ignore"` makes each such claim `unresolved_ignored`"
    data = scan(capsys, write_tree(tmp_path, TREE), 'dependencies = "ignore"\n')[1]["data"]
    claims = by_claim(data)
    assert claims["numpy/random/*.py"]["status"] == claims["numpy/random/"]["status"] == "unresolved_ignored"
    assert data["scan_config"]["dependencies_hits"] == 2


@pytest.mark.parametrize("glob", ["*/numpy/*.py", "numpy*/random/*.py"], ids=["wildcard-first", "wildcard-in-first"])
def test_a_glob_whose_first_part_holds_a_wildcard_gets_no_dependency(tmp_path, capsys, glob):
    # contract: only the first part of the glob, read whole, is compared with the declared names
    claim = by_claim(scan(capsys, write_tree(tmp_path, {**TREE, "AGENTS.md": f"- `{glob}`\n"}), None)[1]["data"])[glob]
    assert (claim["status"], claim["why"]) == ("unresolved", f"glob {glob} {NONE}") and "dependency" not in claim


def test_a_glob_whose_first_part_is_a_directory_of_the_tree_gets_no_dependency(tmp_path, capsys):
    # contract: "A path whose first part is a directory or file of the tree is judged as any other path"
    claim = by_claim(scan(capsys, write_tree(tmp_path, {**TREE, "numpy/core.py": ""}), None)[1]["data"])["numpy/random/*.py"]
    assert (claim["status"], claim["why"]) == ("unresolved", f"glob numpy/random/*.py {NONE}") and "dependency" not in claim


def test_a_gitignored_glob_keeps_the_gitignore_reason_and_gets_no_dependency(tmp_path, capsys):
    # contract: "a path a `.gitignore` rule made `unresolved` keeps that reason and has no `dependency`"
    claim = by_claim(scan(capsys, write_tree(tmp_path, {**TREE, ".gitignore": "/numpy/\n"}), None)[1]["data"])["numpy/random/*.py"]
    assert claim["gitignore"] == ".gitignore:1 (`/numpy/`)" and "dependency" not in claim and NOTE not in claim["why"]
