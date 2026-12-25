# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""A bare name in a guidance list is read in the directory its parent item names, and a bare ``.yml`` under ``.github/`` in
``.github/workflows/`` (docs/repo-evaluation-contract.md, section 8, "A bare name")."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from dokimi.repos.l0.core import Scan
from dokimi.repos.source import GitTree, WorkTree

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


@pytest.mark.parametrize("moved_to", ["ci/lint.yml", "lint.yml"], ids=["elsewhere", "beside-the-guidance-file"])
def test_a_moved_name_under_a_directory_item_fails_not_ok_basename(tmp_path, moved_to):
    got = _claims(tmp_path, {"AGENTS.md": LIST, ".github/workflows/build.yml": FLOW, moved_to: FLOW})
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


def _scan(tmp_path, files: dict[str, str]) -> Scan:
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    return Scan(WorkTree(tmp_path), frozenset())


@pytest.mark.parametrize("name", ["x<.yml", "x>.yml", "{a}.yml", "lint?.yml", "lint[1].yml", "sub/gone.py"])
def test_a_name_that_is_no_plain_file_name_keeps_its_reading_under_a_directory_item(tmp_path, name):
    # `.` and `..` cannot reach it: resolve_path strips the trailing dots of a span, and an empty span is no claim
    scan = _scan(tmp_path, {"sub/AGENTS.md": "x\n", "sub/ci/build.yml": FLOW, "sub/sub/a.py": "x\n"})
    got = scan.resolve_path("sub/AGENTS.md", name, prose=True, under="sub/ci")
    assert got == scan.resolve_path("sub/AGENTS.md", name, prose=True)
    assert got is None or "is read there" not in got[1]


def _yaml_rule(name: str) -> str:
    return (f".github/workflows/ exists but .github/workflows/{name} does not, and no file is named {name}; "
            "a bare .yml name in guidance under .github/ is read in .github/workflows/")


def test_a_deleted_yaml_workflow_named_bare_under_github_fails(tmp_path):
    files = {".github/AGENTS.md": "- Lint runs via `lint.yaml`.\n", ".github/workflows/build.yml": FLOW}
    assert _claims(tmp_path, files, ".github/AGENTS.md")[(1, "lint.yaml")] == ("fail", _yaml_rule("lint.yaml"))


def test_a_present_yaml_workflow_named_bare_under_github_is_ok(tmp_path):
    files = {".github/AGENTS.md": "- Lint runs via `lint.yaml`.\n", ".github/workflows/lint.yaml": FLOW}
    assert _claims(tmp_path, files, ".github/AGENTS.md")[(1, "lint.yaml")] == ("ok", ".github/workflows/lint.yaml")


def test_a_bare_directory_name_ending_in_yml_is_not_read_in_workflows(tmp_path):
    files = {".github/AGENTS.md": "- Lint runs via `lint.yml/`.\n", ".github/workflows/lint.yml": FLOW}
    assert _claims(tmp_path, files, ".github/AGENTS.md")[(1, "lint.yml/")][0] == "unresolved"


@pytest.mark.parametrize("span, directory", [("a b/", "a b"), ("s*/", "s*")], ids=["space", "glob"])
def test_a_parent_span_with_a_space_or_a_glob_names_no_directory(tmp_path, span, directory):
    text = f"- `{span}` stuff\n  - `lint.yml`\n"
    got = _claims(tmp_path, {"AGENTS.md": text, f"{directory}/x.txt": "x\n", "ci/lint.yml": FLOW})
    assert got[(2, "lint.yml")][0] == "ok_basename"


def test_a_root_rooted_parent_span_names_the_directory_at_the_root(tmp_path):
    text = "- `/ci/`\n  - `lint.yml`\n"
    got = _claims(tmp_path, {"sub/AGENTS.md": text, "ci/build.yml": FLOW, "sub/ci/lint.yml": FLOW}, "sub/AGENTS.md")
    assert got[(2, "lint.yml")] == ("fail", "ci/ exists but ci/lint.yml does not; a bare name in a list item under one that names ci/ is read there")


def test_a_root_rooted_parent_span_is_not_tried_below_the_guidance_file(tmp_path):
    text = "- `/ci/`\n  - `lint.yml`\n"
    got = _claims(tmp_path, {"sub/AGENTS.md": text, "sub/ci/lint.yml": FLOW}, "sub/AGENTS.md")
    assert got[(2, "lint.yml")][0] == "ok_basename"


@pytest.mark.parametrize("text, nested", [
    ("- `ci/`\n\t- `lint.yml`\n", True),
    ("- a\n    - `ci/`\n\t- `lint.yml`\n", False),  # under an item: at the top level four columns are indented code (#2245)
    ("- `ci/`\n\n  - `lint.yml`\n", True),
    ("- `ci/`\n  continued here\n  - `lint.yml`\n", True),
    ("- `ci/`\nA paragraph.\n  - `lint.yml`\n", False),
], ids=["tab", "tab-is-four-columns", "blank-line", "indented-line", "paragraph"])
def test_what_nests_a_list_item(tmp_path, text, nested):
    got = _claims(tmp_path, {"AGENTS.md": text, "ci/build.yml": FLOW, "other/lint.yml": FLOW})
    line = text.count("\n")
    assert got[(line, "lint.yml")][0] == ("fail" if nested else "ok_basename")


def test_a_parent_span_that_leaves_the_guidance_files_directory_names_no_directory(tmp_path):
    text = "- `../ci/`\n  - `lint.yml`\n"
    got = _claims(tmp_path, {"sub/AGENTS.md": text, "ci/build.yml": FLOW, "other/lint.yml": FLOW}, "sub/AGENTS.md")
    assert got[(2, "lint.yml")][0] == "ok_basename"


_IGNORED_AS_A_FILE = "lint.yml\n!lint.yml/\n"  # ignored as a file; only a directory of that name is re-included


def test_a_missing_name_that_a_gitignore_ignores_as_a_file_is_not_a_fail_under_a_directory_item(tmp_path):
    got = _claims(tmp_path, {"AGENTS.md": "- `ci/`\n  - `lint.yml`\n", "ci/build.yml": FLOW, ".gitignore": _IGNORED_AS_A_FILE})
    assert got[(2, "lint.yml")][0] == "unresolved"


def test_a_missing_workflow_that_a_gitignore_ignores_as_a_file_is_not_a_fail_under_github(tmp_path):
    files = {".github/AGENTS.md": "- Lint runs via `lint.yml`.\n", ".github/workflows/build.yml": FLOW, ".gitignore": _IGNORED_AS_A_FILE}
    assert _claims(tmp_path, files, ".github/AGENTS.md")[(1, "lint.yml")][0] == "unresolved"


def test_a_bare_name_that_is_no_yml_stays_unresolved_under_github(tmp_path):
    files = {".github/AGENTS.md": "- Lint runs via `lint.sh`.\n", ".github/workflows/build.yml": FLOW}
    assert _claims(tmp_path, files, ".github/AGENTS.md")[(1, "lint.sh")][0] == "unresolved"


def test_an_alternative_of_a_brace_is_judged_as_prose_only_for_a_prose_span(tmp_path):
    scan = _scan(tmp_path, {"AGENTS.md": "x\n"})
    prose, plain = scan.resolve_path("AGENTS.md", "conf/{a,b}.toml", prose=True), scan.resolve_path("AGENTS.md", "conf/{a,b}.toml")
    assert prose and prose[0] == "fail"
    assert plain and plain[0] == "unresolved"


_GITMODULES = '[submodule "m"]\n\tpath = third_party/mod\n\turl = https://example.invalid/m.git\n'


def _git_scan(root, extra: dict[str, str]) -> Scan:
    files = {"AGENTS.md": "See `mod/`.\n", ".gitmodules": _GITMODULES, **extra}
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    git = ["git", "-C", str(root)]
    for args in (["init", "-q"], ["add", "-A"], ["update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},third_party/mod"],
                 ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "g"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    sha = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    scan = Scan(GitTree(root / ".git", sha), frozenset())
    scan.check_file("AGENTS.md")
    return scan


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_bare_name_whose_only_match_is_a_submodule_stays_unresolved(tmp_path):
    assert [c.status for c in _git_scan(tmp_path, {}).claims] == ["unresolved"]


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_bare_name_matching_a_submodule_and_a_held_directory_is_ok_basename(tmp_path):
    assert [c.status for c in _git_scan(tmp_path, {"docs/mod/x.md": "x\n"}).claims] == ["ok_basename"]


DESCRIBED = "- **Workflows:** `.github/workflows/`\n  - `ci.yml` — builds the `pyproject.toml` project and checks every `AGENTS.md`\n"
PYPROJECT = '[project]\nname = "r"\n'


def test_a_root_file_a_description_names_is_ok_at_the_root(tmp_path):
    got = _claims(tmp_path, {"AGENTS.md": DESCRIBED, ".github/workflows/ci.yml": FLOW, "pyproject.toml": PYPROJECT})
    assert got[(2, "ci.yml")] == ("ok", ".github/workflows/ci.yml")
    assert got[(2, "pyproject.toml")][0] == "ok"
    assert got[(2, "AGENTS.md")][0] == "ok"
    assert not [c for c in got.values() if c[0] == "fail"]


def test_a_later_span_that_resolves_nowhere_is_unresolved_not_a_fail_in_the_parents_directory(tmp_path):
    text = LIST.replace("lint checks", "runs after `nowhere.cfg`")
    got = _claims(tmp_path, {"AGENTS.md": text, ".github/workflows/lint.yml": FLOW})
    assert got[(4, "lint.yml")] == ("ok", ".github/workflows/lint.yml")
    assert got[(4, "nowhere.cfg")][0] == "unresolved"


def test_a_later_span_on_a_continuation_line_is_read_outside_the_list(tmp_path):
    text = "- **Workflows:** `.github/workflows/`\n  - `lint.yml` runs\n    after `pyproject.toml`\n"
    got = _claims(tmp_path, {"AGENTS.md": text, ".github/workflows/lint.yml": FLOW, "pyproject.toml": PYPROJECT})
    assert got[(2, "lint.yml")][0] == "ok"
    assert got[(3, "pyproject.toml")][0] == "ok"


def test_a_later_span_that_names_a_file_of_the_parents_directory_is_ok_basename(tmp_path):
    text = LIST.replace("lint checks", "runs before `build.yml`")
    got = _claims(tmp_path, {"AGENTS.md": text, ".github/workflows/lint.yml": FLOW, ".github/workflows/build.yml": FLOW})
    assert got[(4, "build.yml")][0] == "ok_basename"


def test_a_sibling_item_has_its_own_first_span_read_in_the_parents_directory(tmp_path):
    text = "- `.github/workflows/`\n  - `lint.yml` and `pyproject.toml`\n  - `gone.yml` and `AGENTS.md`\n"
    got = _claims(tmp_path, {"AGENTS.md": text, ".github/workflows/lint.yml": FLOW, "pyproject.toml": PYPROJECT})
    assert got[(2, "lint.yml")][0] == "ok"
    assert got[(3, "gone.yml")][0] == "fail"
    assert got[(3, "AGENTS.md")][0] == "ok"


def test_a_deeper_item_keeps_its_own_first_span_reading(tmp_path):
    text = "- `ci/`\n  - `ci/jobs/` run by `pyproject.toml`\n    - `lint.yml` and `pyproject.toml`\n"
    got = _claims(tmp_path, {"AGENTS.md": text, "ci/jobs/lint.yml": FLOW, "pyproject.toml": PYPROJECT})
    assert got[(3, "lint.yml")] == ("ok", "ci/jobs/lint.yml")
    assert got[(3, "pyproject.toml")][0] == "ok"


def test_a_later_path_span_of_an_item_keeps_its_reading(tmp_path):
    text = "- `.github/workflows/`\n  - `lint.yml` and `ci/build.yml`\n"
    got = _claims(tmp_path, {"AGENTS.md": text, ".github/workflows/lint.yml": FLOW, "ci/build.yml": FLOW})
    assert got[(2, "lint.yml")][0] == "ok"
    assert got[(2, "ci/build.yml")] == ("ok", "ci/build.yml")
