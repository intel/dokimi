# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""A bare name in a guidance list is read in the directory its parent item names, and a bare ``.yml`` under ``.github/`` in
``.github/workflows/`` (docs/repo-evaluation-contract.md, section 8, "A bare name")."""

from __future__ import annotations

import pytest

from dokimi.repos.l0.core import Scan
from dokimi.repos.source import WorkTree

FLOW = "name: x\non: push\njobs: {}\n"
LIST = "# Notes\n\n- **Workflows:** `.github/workflows/`\n  - `lint.yml` — lint checks\n"
RULE_1 = ".github/workflows/ exists but .github/workflows/lint.yml does not; a bare name in a list item under one that names .github/workflows/ is read there"
RULE_2 = (".github/workflows/ exists but .github/workflows/lint.yml does not, and no file is named lint.yml; "
          "a bare .yml name in guidance under .github/ is read in .github/workflows/")


def _claims(tmp_path, files: dict[str, str], guidance: str = "AGENTS.md"):
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    scan = Scan(WorkTree(tmp_path), frozenset())
    scan.check_file(guidance)
    return {(c.line, c.claim): (c.status, c.why) for c in scan.claims}


def test_a_name_under_a_directory_item_is_ok_where_it_is(tmp_path):
    got = _claims(tmp_path, {"AGENTS.md": LIST, ".github/workflows/lint.yml": FLOW})
    assert got[(4, "lint.yml")] == ("ok", ".github/workflows/lint.yml")


def test_a_deleted_name_under_a_directory_item_fails(tmp_path):
    got = _claims(tmp_path, {"AGENTS.md": LIST, ".github/workflows/build.yml": FLOW})
    assert got[(4, "lint.yml")] == ("fail", RULE_1)


def test_a_moved_name_under_a_directory_item_fails_not_ok_basename(tmp_path):
    got = _claims(tmp_path, {"AGENTS.md": LIST, ".github/workflows/build.yml": FLOW, "ci/lint.yml": FLOW})
    assert got[(4, "lint.yml")] == ("fail", RULE_1)


def test_a_rooted_name_is_unchanged(tmp_path):
    text = LIST.replace("`lint.yml`", "`.github/workflows/lint.yml`")
    got = _claims(tmp_path, {"AGENTS.md": text, ".github/workflows/build.yml": FLOW})
    assert got[(4, ".github/workflows/lint.yml")] == (
        "fail", ".github/workflows/ exists but .github/workflows/lint.yml does not")


def test_a_name_under_an_item_with_no_directory_span_keeps_its_reading(tmp_path):
    text = "- **Workflows:** lint and build\n  - `lint.yml`\n- **Run:** `make`\n  - `lint.yml`\n"
    got = _claims(tmp_path, {"AGENTS.md": text, "ci/lint.yml": FLOW})
    assert got[(2, "lint.yml")][0] == got[(4, "lint.yml")][0] == "ok_basename"


def test_a_name_that_is_not_nested_keeps_its_reading(tmp_path):
    text = "- **Workflows:** `.github/workflows/`\n\n`lint.yml` is the lint job.\n\n- `lint.yml`\n"
    got = _claims(tmp_path, {"AGENTS.md": text, "ci/lint.yml": FLOW, ".github/workflows/build.yml": FLOW})
    assert got[(3, "lint.yml")][0] == got[(5, "lint.yml")][0] == "ok_basename"


def test_a_paragraph_between_ends_the_nesting(tmp_path):
    text = "- `.github/workflows/`\n\nSome text.\n\n  - `lint.yml`\n"
    got = _claims(tmp_path, {"AGENTS.md": text, "ci/lint.yml": FLOW, ".github/workflows/build.yml": FLOW})
    assert got[(5, "lint.yml")][0] == "ok_basename"


def test_a_parent_span_of_the_root_names_no_directory(tmp_path):
    text = "- `.` and `/`\n  - `lint.yml`\n"
    got = _claims(tmp_path, {"AGENTS.md": text, "ci/lint.yml": FLOW})
    assert got[(2, "lint.yml")][0] == "ok_basename"


def test_the_parent_directory_is_tried_at_the_guidance_files_directory(tmp_path):
    text = "- `docs/`\n  - `a.md`\n  - `gone.md`\n"
    got = _claims(tmp_path, {"sub/AGENTS.md": text, "sub/docs/a.md": "x\n", "elsewhere/gone.md": "x\n"}, "sub/AGENTS.md")
    assert got[(2, "a.md")] == ("ok", "sub/docs/a.md")
    assert got[(3, "gone.md")][0] == "fail"


def test_a_sibling_item_names_no_directory_for_its_neighbour(tmp_path):
    text = "- `.github/workflows/`\n- `lint.yml`\n"
    got = _claims(tmp_path, {"AGENTS.md": text, "ci/lint.yml": FLOW, ".github/workflows/build.yml": FLOW})
    assert got[(2, "lint.yml")][0] == "ok_basename"


def test_a_parent_with_two_directory_spans_keeps_the_reading(tmp_path):
    text = "- `.github/workflows/` and `ci/`\n  - `lint.yml`\n"
    got = _claims(tmp_path, {"AGENTS.md": text, "ci/lint.yml": FLOW, ".github/workflows/build.yml": FLOW})
    assert got[(2, "lint.yml")][0] == "ok_basename"


def test_a_parent_span_that_is_not_a_directory_keeps_the_reading(tmp_path):
    text = "- `ci/lint.yml`\n  - `build.yml`\n"
    got = _claims(tmp_path, {"AGENTS.md": text, "ci/lint.yml": FLOW, "other/build.yml": FLOW})
    assert got[(2, "build.yml")][0] == "ok_basename"


def test_a_grandparent_directory_serves_when_the_parent_has_no_span(tmp_path):
    text = "- `ci/`\n  - Jobs\n    - `lint.yml`\n"
    got = _claims(tmp_path, {"AGENTS.md": text, "ci/build.yml": FLOW, "other/lint.yml": FLOW})
    assert got[(3, "lint.yml")] == ("fail", "ci/ exists but ci/lint.yml does not; a bare name in a list item under one that names ci/ is read there")


def test_a_grandparent_directory_does_not_serve_when_the_parent_has_a_span(tmp_path):
    text = "- `ci/`\n  - `make`\n    - `lint.yml`\n"
    got = _claims(tmp_path, {"AGENTS.md": text, "ci/build.yml": FLOW, "other/lint.yml": FLOW})
    assert got[(3, "lint.yml")][0] == "ok_basename"


def test_the_rule_is_not_specific_to_workflows(tmp_path):
    text = "1. Modules under `mkl/`\n   1. `core.py`\n   2. `gone.py`\n"
    got = _claims(tmp_path, {"AGENTS.md": text, "mkl/core.py": "x\n", "other/gone.py": "x\n"})
    assert got[(2, "core.py")] == ("ok", "mkl/core.py")
    assert got[(3, "gone.py")][0] == "fail"


def test_a_guidance_file_under_github_reads_a_bare_yml_in_workflows(tmp_path):
    files = {".github/AGENTS.md": "- Lint runs via `lint.yml`.\n", ".github/workflows/lint.yml": FLOW}
    assert _claims(tmp_path, files, ".github/AGENTS.md")[(1, "lint.yml")] == ("ok", ".github/workflows/lint.yml")


def test_a_deleted_workflow_named_bare_under_github_fails(tmp_path):
    files = {".github/AGENTS.md": "- Lint runs via `lint.yml`.\n", ".github/workflows/build.yml": FLOW}
    assert _claims(tmp_path, files, ".github/AGENTS.md")[(1, "lint.yml")] == ("fail", RULE_2)


def test_a_yml_another_file_has_keeps_ok_basename_under_github(tmp_path):
    files = {".github/AGENTS.md": "- The action is `action.yml`.\n", ".github/workflows/build.yml": FLOW,
             "actions/setup/action.yml": FLOW}
    got = _claims(tmp_path, files, ".github/AGENTS.md")
    assert got[(1, "action.yml")] == ("ok_basename", "bare name; 1 match(es), e.g. actions/setup/action.yml")


def test_a_bare_yml_outside_github_keeps_its_reading(tmp_path):
    files = {"AGENTS.md": "- Lint runs via `lint.yml`.\n", ".github/workflows/build.yml": FLOW}
    assert _claims(tmp_path, files)[(1, "lint.yml")][0] == "unresolved"


def test_a_bare_yml_under_github_without_a_workflows_directory_stays_unresolved(tmp_path):
    files = {".github/AGENTS.md": "- Lint runs via `lint.yml`.\n"}
    assert _claims(tmp_path, files, ".github/AGENTS.md")[(1, "lint.yml")][0] == "unresolved"


@pytest.mark.parametrize("name", ["lint.yml", "lint.yaml"])
def test_the_list_rule_wins_over_the_workflows_rule_under_github(tmp_path, name):
    text = f"- Jobs in `ci/`\n  - `{name}`\n"
    files = {".github/AGENTS.md": text, "ci/build.yml": FLOW, f".github/workflows/{name}": FLOW}
    got = _claims(tmp_path, files, ".github/AGENTS.md")
    assert got[(2, name)] == ("fail", f"ci/ exists but ci/{name} does not; a bare name in a list item under one that names ci/ is read there")
