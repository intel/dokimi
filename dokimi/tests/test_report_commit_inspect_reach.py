# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Contract §7 and §8.1 (#1952): the ``repo`` block of ``repo inspect`` and of a ``repo reach`` probe names the commit of a
git working tree in ``head`` and ``dirty``, read as ``repo scan`` reads them (``dokimi.repos.worktree_head``)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

from dokimi import cli
from dokimi.artifacts import ArtifactValidationError, load_artifact, validate_artifact
from dokimi.repos import WorkTree, load_manifest
from dokimi.repos.harness_profile import load_profile
from dokimi.repos.environment import inspect_repo
from dokimi.repos.reach import ReachError, run_reach
from dokimi.repos.receipt import check_receipt_provenance, check_saved_reach
from tests.repo_eval_fixture import git, write

FIXTURES = Path(__file__).parent / "fixtures" / "artifacts"


@pytest.fixture
def work(tmp_path, monkeypatch) -> Path:
    """A git working tree with one commit; the user's git config and a repository above are not read."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    root = tmp_path / "work"
    write(root, "AGENTS.md", "# Notes\n")
    write(root, "tests/test_a.py", "def test_a():\n    pass\n")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    return root


def _inspect(monkeypatch, tmp_path: Path, source: str) -> dict:
    out = tmp_path / "environment.json"
    monkeypatch.setattr("sys.argv", ["dokimi", "repo", "inspect", source, "--out", str(out)])
    cli.main()
    return load_artifact("repo_environment", out)["repo"]


def test_inspect_of_a_clean_working_tree_names_its_commit_and_keeps_sha_null(work, tmp_path, monkeypatch):
    repo = _inspect(monkeypatch, tmp_path, str(work))
    assert (repo["head"], repo["dirty"], repo["sha"]) == (git(work, "rev-parse", "HEAD"), False, None)


@pytest.mark.parametrize("change", ["tracked", "untracked"])
def test_inspect_of_an_edited_working_tree_is_dirty(work, tmp_path, monkeypatch, change):
    write(work, "AGENTS.md" if change == "tracked" else "new.txt", "changed\n")
    repo = _inspect(monkeypatch, tmp_path, str(work))
    assert (repo["head"], repo["dirty"]) == (git(work, "rev-parse", "HEAD"), True)


def test_inspect_of_a_directory_that_is_no_git_top_level_has_no_head(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    write(tmp_path / "plain", "AGENTS.md", "# Notes\n")
    repo = _inspect(monkeypatch, tmp_path, str(tmp_path / "plain"))
    assert ("head" in repo, repo["head"], repo["dirty"]) == (True, None, None)


def test_inspect_of_a_pinned_revision_keeps_sha_and_has_no_head(work, tmp_path, monkeypatch):
    repo = _inspect(monkeypatch, tmp_path, f"{work}@HEAD")
    assert (repo["sha"], repo["head"], repo["dirty"]) == (git(work, "rev-parse", "HEAD"), None, None)


def test_inspect_names_the_tree_as_it_was_opened_not_as_it_changed_during_the_run(work):
    tree = WorkTree(work)
    commit = git(work, "rev-parse", "HEAD")
    first = inspect_repo(tree)["repo"]
    write(work, "late.txt", "x\n")
    second = inspect_repo(tree)["repo"]  # the head of a tree is read once (worktree_head.head_of)
    assert [(r["head"], r["dirty"]) for r in (first, second)] == [(commit, False)] * 2


def _plain_tree(parent: Path) -> Path:
    root = parent / "repo"
    write(root, "AGENTS.md", "# root agents\n")
    write(root, "evals/tasks/.keep", "")
    write(root, "evals/repo-eval.yaml", yaml.safe_dump({
        "schema": "repo_manifest.v1", "id": "toy", "eval_dir": "evals", "guidance": {"globs": ["**/AGENTS.md"]},
        "entry_points": {"grade": "python3 evals/grade.py {run_dir}"}, "tasks": "evals/tasks"}))
    return root


def _reach(tmp_path: Path, monkeypatch, root: Path) -> dict:
    """run_reach over ``root`` with the harness stubbed (no process starts): every scenario ends in an error row."""
    import dokimi.repos.reach as reach

    def no_run(profile, scenario, *_rest):
        return None, {"id": scenario.id, "cwd": scenario.cwd, "tools": scenario.tools, "read": scenario.read,
                      "returncode": None, "error": "stubbed", "cost_usd": None, "num_turns": None, "reported": [],
                      "unknown": [], "prose": None, "_stdout": ""}

    monkeypatch.setattr(reach, "_run_one", no_run)
    monkeypatch.setattr(reach, "checked_version", lambda *args, **kwargs: "1.0")
    profile = tmp_path / "fake.yaml"
    profile.write_text(yaml.safe_dump({
        "schema": "harness_profile.v1", "name": "fake", "bin": sys.executable,
        "version_cmd": ["{bin}", "--version"], "invoke": ["{bin}", "-p", "{prompt}", "--model", "{model}", "{tools}"],
        "tools": {"none": ["--tools", ""], "read": ["--tools", "Read"]}, "config_dir_env": "FAKE_CONFIG_DIR",
        "env_allow": ["PATH"], "trace": "claude-stream-json", "guidance": {"names": ["AGENTS.md"]}}), encoding="utf-8")
    tree = WorkTree(root)
    (tmp_path / "ws").mkdir(exist_ok=True)
    return run_reach(tree=tree, manifest=load_manifest(tree, "evals/repo-eval.yaml"), profile=load_profile(profile),
                     model="m", out_dir=tmp_path / "out", work_dir=tmp_path / "ws")


def _reach_tree(tmp_path: Path) -> Path:
    root = _plain_tree(tmp_path)
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    return root


def test_reach_of_a_clean_working_tree_names_its_commit_and_keeps_sha_null(tmp_path, monkeypatch):
    root = _reach_tree(tmp_path)
    repo = _reach(tmp_path, monkeypatch, root)["repo"]
    assert (repo["head"], repo["dirty"], repo["sha"]) == (git(root, "rev-parse", "HEAD"), False, None)


def test_reach_of_an_edited_working_tree_is_dirty_and_a_directory_without_git_has_no_head(tmp_path, monkeypatch):
    root = _reach_tree(tmp_path)
    write(root, "scratch.txt", "x\n")
    repo = _reach(tmp_path, monkeypatch, root)["repo"]
    assert (repo["head"], repo["dirty"]) == (git(root, "rev-parse", "HEAD"), True)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    plain = _reach(tmp_path / "other", monkeypatch, _plain_tree(tmp_path / "other"))["repo"]
    assert (plain["head"], plain["dirty"]) == (None, None)


def test_a_probe_of_a_working_tree_with_a_head_is_still_refused_by_the_receipt_check(tmp_path, monkeypatch):
    """§7: the receipt reads ``repo.sha``: the commit ``head`` names is not a pin, the tree can change after the probe."""
    root = _reach_tree(tmp_path)
    reach = _reach(tmp_path, monkeypatch, root)
    assert reach["repo"]["head"]
    check_saved_reach(reach, "toy", reach["harness"]["name"], None)
    with pytest.raises(ReachError, match="probed from a working tree"):
        check_receipt_provenance(reach, git(root, "rev-parse", "HEAD"))


def _fixture(name: str, **repo_keys) -> dict:
    doc = json.loads((FIXTURES / f"{name}.v1.json").read_text(encoding="utf-8"))
    for key in ("head", "dirty"):
        doc["repo"].pop(key, None)  # the fixture of an inspection holds both, as a report of today does
    doc["repo"].update(repo_keys)
    return doc


@pytest.mark.parametrize("kind", ["repo_environment", "guidance_reach"])
def test_the_schemas_take_head_and_dirty_and_reports_without_them(kind):
    """The widening is in place: a report saved with neither key still validates."""
    old = _fixture(kind)
    assert "head" not in old["repo"] and "dirty" not in old["repo"]
    validate_artifact(kind, old)
    validate_artifact(kind, _fixture(kind, head="a" * 40, dirty=True))
    validate_artifact(kind, _fixture(kind, head=None, dirty=None))


@pytest.mark.parametrize("kind", ["repo_environment", "guidance_reach"])
@pytest.mark.parametrize("keys", [{"head": "abc"}, {"head": 12}, {"head": "A" * 40}, {"head": "a" * 40 + "\n"},
                                  {"dirty": "yes"}, {"dirty": 1}])
def test_the_schemas_refuse_a_head_or_dirty_of_the_wrong_shape(kind, keys):
    with pytest.raises(ArtifactValidationError):
        validate_artifact(kind, _fixture(kind, **keys))
