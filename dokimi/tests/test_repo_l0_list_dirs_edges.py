# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The edges of a bare name read in the directory a parent list item names, or in ``.github/workflows/``
(docs/repo-evaluation-contract.md, section 8, "A bare name"): submodules, links, explicit relative paths, and what makes an
item nested."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from dokimi.repos.l0 import scan_repo
from dokimi.repos.l0.core import Scan
from dokimi.repos.source import GitTree, WorkTree
from tests.test_repo_l0_cases import _by_file, _linked_repo, _manifest
from tests.test_repo_l0_gitlink import _tree_with_lone_gitlink

FLOW = "name: x\non: push\njobs: {}\n"


def _status(tmp_path, files: dict[str, str], claim: str, line: int | None = None, links: dict[str, str] | None = None) -> str:
    repo = _linked_repo(tmp_path / "r", {"ev/tasks/t/task.json": "{}", **files}, links or {})
    payload = scan_repo(repo, _manifest())
    rows = [c["status"] for c in payload["claims"] if c["claim"] == claim and c["file"].endswith("AGENTS.md") and line in (None, c["line"])]
    assert len(rows) == 1
    return rows[0]


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
@pytest.mark.parametrize("agents, name", [
    ("- `third_party/mod/`\n  - `config.toml`\n", "config.toml"),
    ("See `third_party/mod/config.toml`.\n", "third_party/mod/config.toml"),
], ids=["under-a-directory-item", "written-in-full"])
def test_a_bare_name_under_a_submodule_directory_item_stays_unresolved(tmp_path, agents, name):
    payload = scan_repo(_tree_with_lone_gitlink(tmp_path, agents), _manifest())
    rows = [c for c in payload["claims"] if c["file"] == "AGENTS.md" and c["claim"] == name]
    assert [(c["status"], c["why"]) for c in rows] == [("unresolved", "inside the submodule third_party/mod, which this snapshot does not hold")]


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_workflow_name_under_a_submodule_workflows_directory_stays_unresolved(tmp_path):
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "AGENTS.md").write_text("See `lint.yml`.\n", encoding="utf-8")
    (tmp_path / "ev/tasks/t").mkdir(parents=True)
    (tmp_path / "ev/tasks/t/task.json").write_text("{}", encoding="utf-8")
    git = ["git", "-C", str(tmp_path)]
    for args in (["init", "-q"], ["add", "-A"], ["update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},.github/workflows"],
                 ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "g"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    sha = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    got = _by_file(scan_repo(GitTree(tmp_path / ".git", sha), _manifest()))
    assert got[(".github/AGENTS.md", "lint.yml")] == (
        "unresolved", "inside the submodule .github/workflows, which this snapshot does not hold")


def test_a_name_under_a_linked_directory_item_is_unresolved_when_the_target_gitignore_ignores_it(tmp_path):
    files = {"AGENTS.md": "- `owner/`\n  - `gen.cfg`\n", "src/pkg/x": "", "src/pkg/.gitignore": "*.cfg\n"}
    assert _status(tmp_path, files, "gen.cfg", links={"owner": "src/pkg"}) == "unresolved"


def test_a_workflow_name_under_a_linked_workflows_directory_is_unresolved_when_the_target_gitignore_ignores_it(tmp_path):
    files = {".github/AGENTS.md": "See `gen.yml`.\n", "ci/x": "", "ci/.gitignore": "gen.yml\n"}
    repo = _linked_repo(tmp_path / "r", {"ev/tasks/t/task.json": "{}", **files}, {".github/workflows": "../ci"})
    got = _by_file(scan_repo(repo, _manifest()))
    assert got[(".github/AGENTS.md", "gen.yml")][0] == "unresolved"


@pytest.mark.parametrize("written", ["./generated.yml", "/generated.yml", "../generated.yml"])
def test_an_explicit_path_is_not_read_in_the_workflows_directory(tmp_path, written):
    scan = Scan(WorkTree(_write(tmp_path, {".github/AGENTS.md": "x\n", ".github/workflows/build.yml": FLOW})), frozenset())
    got = scan.resolve_path(".github/AGENTS.md", written)
    assert got is not None and got[0] == "unresolved"


def test_a_bare_workflow_name_is_read_in_the_workflows_directory(tmp_path):
    scan = Scan(WorkTree(_write(tmp_path, {".github/AGENTS.md": "x\n", ".github/workflows/build.yml": FLOW})), frozenset())
    got = scan.resolve_path(".github/AGENTS.md", "generated.yml")
    assert got is not None and got[0] == "fail"


def _check(root, files: dict[str, str], guidance: str = "AGENTS.md") -> dict[str, str]:
    scan = Scan(WorkTree(_write(root, files)), frozenset())
    scan.check_file(guidance)
    return {c.claim: c.status for c in scan.claims}


@pytest.mark.parametrize("guidance, text, files, name", [
    (".github/workflows/AGENTS.md", "Actions runs the `.lock.yml`.\n", {".github/workflows/triage.lock.yml": FLOW}, ".lock.yml"),
    ("AGENTS.md", "- `src/` holds the code\n  - tests end in `.test.ts`\n", {"src/a.test.ts": ""}, ".test.ts"),
    ("AGENTS.md", "- `src/` holds the code\n  - locks end in `.lock.yml`\n", {"src/a.lock.yml": ""}, ".lock.yml"),
    ("AGENTS.md", "- `src/` holds the code\n  - types end in `.d.ts`\n", {"src/a.d.ts": ""}, ".d.ts"),
], ids=["workflows-directory", "test-ts", "lock-yml", "d-ts"])
def test_a_file_suffix_in_a_code_span_is_not_failed_as_a_missing_file(tmp_path, guidance, text, files, name):
    assert _check(tmp_path, {guidance: text, **files}, guidance)[name] in ("unresolved", "ok_basename")


@pytest.mark.parametrize("files", [{}, {".pre-commit-config.yaml": ""}], ids=["deleted", "only-at-the-root"])
def test_a_missing_dotfile_under_a_directory_item_still_fails(tmp_path, files):
    text = "- `src/` holds the code\n  - hooks in `.pre-commit-config.yaml`\n"
    assert _check(tmp_path, {"AGENTS.md": text, "src/a.py": "", **files})[".pre-commit-config.yaml"] == "fail"


def _write(root, files: dict[str, str]):
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


_TREE = {"ci/build.yml": FLOW, "elsewhere/lint.yml": FLOW}


@pytest.mark.parametrize("agents, line, want", [
    ("- `ci/`\n  - Files:\n    `lint.yml`\n", 3, "fail"),  # the name continues a nested item
    ("- Files in\n  `ci/`\n  - `lint.yml`\n", 3, "fail"),  # the directory is on a continuation line of the parent
    ("- `ci/`\n  - Files:\n    - `lint.yml`\n", 3, "fail"),
    ("- `ci/`\n - `lint.yml`\n", 2, "ok_basename"),  # one space: a sibling, the content starts at column 2
    ("1. `ci/`\n  - `lint.yml`\n", 2, "ok_basename"),  # the content of `1. ` starts at column 3
    ("1. `ci/`\n   - `lint.yml`\n", 2, "fail"),
    ("- `ci/`\n\n```text\nexample\n```\n\n  - `lint.yml`\n", 7, "ok_basename"),  # a fence outside the item ends it
    ("- `ci/`\n\n  ```text\n  example\n  ```\n\n  - `lint.yml`\n", 7, "fail"),  # a fence inside the item does not
    ("-\t`ci/`\n    - `lint.yml`\n", 2, "fail"),  # a tab after the marker runs to column 4, where the child starts
    ("- `ci/`\n  - Files:\n  `lint.yml`\n", 3, "ok_basename"),  # indented to the parent's content only: the parent's line
])
def test_what_nests_an_item(tmp_path, agents, line, want):
    assert _status(tmp_path, {"AGENTS.md": agents, **_TREE}, "lint.yml", line) == want


def test_a_tab_indented_fence_after_an_item_and_the_line_after_it_are_indented_code(tmp_path):
    """A tab is four columns, short of the item's content at five, so CommonMark reads the fence and the line after it as indented code: no claim (#2245)."""
    agents = "-    `ci/`\n\n\t```text\n\texample\n\t```\n\n     - `lint.yml`\n"
    payload = scan_repo(_linked_repo(tmp_path / "r", {"ev/tasks/t/task.json": "{}", "AGENTS.md": agents, **_TREE}, {}), _manifest())
    assert [c["claim"] for c in payload["claims"] if c["file"] == "AGENTS.md"] == ["ci/"]


def test_a_line_back_at_an_ancestor_item_closes_the_deeper_items(tmp_path):
    agents = "- `ci/`\n  - `other/`\n\n  Parent paragraph.\n\n    - `lint.yml`\n"
    assert _status(tmp_path, {"AGENTS.md": agents, **_TREE, "other/lint.yml": FLOW}, "lint.yml", 6) == "fail"
