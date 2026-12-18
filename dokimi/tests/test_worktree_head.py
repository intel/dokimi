# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`repo scan` of a working tree records the commit it was at, in `repo.head` and `repo.dirty` (#1877).

The tree reads them through `dokimi.repos.worktree_head`, here by way of the CLI.

The contract is §8 of docs/repo-evaluation-contract.md: "`head` is the commit `HEAD` pointed at when the scan opened a
git working tree, `dirty` whether a tracked file differs from it or an untracked file exists, both `null` for a
pinned source and for a directory that is no git top level; `sha` stays `null` for a working tree".
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from dokimi import cli, process
from dokimi.artifacts import ArtifactValidationError, load_artifact, validate_artifact
from dokimi.repos.receipt import check_receipt_provenance
from dokimi.repos.reach import ReachError
from dokimi.repos.source import WorkTree
from dokimi.repos.worktree_head import head_of, read_head
from tests.repo_eval_fixture import git, write

MANIFEST = """schema: repo_manifest.v1
id: head-scan
source: {url: https://github.com/example/head-scan}
guidance:
  globs: ["AGENTS.md"]
"""
NOTES = "# Notes\n\n- Build with `scripts/build.sh`.\n"


def _tree(root: Path) -> Path:
    write(root, ".agent-eval/repo-eval.yaml", MANIFEST)
    write(root, "AGENTS.md", NOTES)
    write(root, "scripts/build.sh", "echo hi\n")
    return root


@pytest.fixture
def work(tmp_path, monkeypatch) -> Path:
    """A git working tree with one commit; cwd is ``tmp_path``. The user's git config and a repository above are not read."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    root = _tree(tmp_path / "work")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    return root


def _scan(monkeypatch, tmp_path: Path, source: str, *flags: str) -> dict:
    out = tmp_path / "report.json"
    monkeypatch.setattr("sys.argv", ["dokimi", "repo", "scan", source, "--out", str(out), *flags])
    cli.main()
    return load_artifact("repo_readiness", out)["repo"]


def test_a_clean_working_tree_names_its_commit_and_keeps_sha_null(work, tmp_path, monkeypatch):
    """§8: `head` is the commit `HEAD` pointed at, `dirty` is false for a clean tree, `sha` stays null."""
    repo = _scan(monkeypatch, tmp_path, str(work))
    assert (repo.get("head"), repo.get("dirty"), repo["sha"]) == (git(work, "rev-parse", "HEAD"), False, None)


@pytest.mark.parametrize("change", ["tracked", "untracked"])
def test_a_tracked_edit_or_an_untracked_file_makes_the_tree_dirty(work, tmp_path, monkeypatch, change):
    """§8: `dirty` is whether a tracked file differs from `HEAD` or an untracked file exists."""
    write(work, "AGENTS.md" if change == "tracked" else "new.txt", "changed\n")
    repo = _scan(monkeypatch, tmp_path, str(work))
    assert (repo.get("head"), repo.get("dirty")) == (git(work, "rev-parse", "HEAD"), True)


def test_an_ignored_untracked_file_does_not_make_the_tree_dirty(work, tmp_path, monkeypatch):
    """§8: an untracked file that `.gitignore` lists is not one the tree has: `dirty` stays false."""
    write(work, ".gitignore", "junk.txt\n")
    git(work, "add", ".gitignore")
    git(work, "commit", "-qm", "ignore")
    write(work, "junk.txt", "x\n")
    assert _scan(monkeypatch, tmp_path, str(work)).get("dirty") is False


def test_a_user_setting_that_hides_untracked_files_does_not_hide_them(work, tmp_path, monkeypatch):
    """§8: an untracked file counts however `status.showUntrackedFiles` is set."""
    git(work, "config", "status.showUntrackedFiles", "no")
    write(work, "new.txt", "x\n")
    assert _scan(monkeypatch, tmp_path, str(work)).get("dirty") is True


def test_a_directory_that_is_no_git_working_tree_has_no_head(tmp_path, monkeypatch):
    """§8: `head` and `dirty` are null for a directory that is no git top level."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    root = _tree(tmp_path / "plain")
    repo = _scan(monkeypatch, tmp_path, str(root))
    assert ("head" in repo, repo.get("head"), repo.get("dirty")) == (True, None, None)


def test_a_subdirectory_of_a_working_tree_does_not_take_the_parents_head(work, tmp_path, monkeypatch):
    """§8: a directory below the top level of a repository has no `head`: it is not a git top level."""
    sub = _tree(work / "sub")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "sub")
    repo = _scan(monkeypatch, tmp_path, str(sub))
    assert ("head" in repo, repo.get("head"), repo.get("dirty")) == (True, None, None)


def test_a_pinned_source_keeps_sha_and_has_no_head(work, tmp_path, monkeypatch):
    """§8: `head` and `dirty` are null for a pinned source, whose `sha` names the commit."""
    repo = _scan(monkeypatch, tmp_path, f"{work}@HEAD")
    assert (repo["sha"], repo.get("head", "absent"), repo.get("dirty", "absent")) == (git(work, "rev-parse", "HEAD"), None, None)


def test_a_repository_with_no_commit_has_no_head(tmp_path, monkeypatch):
    """§8: a repository whose `HEAD` is unborn gives null, not an error."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    root = _tree(tmp_path / "fresh")
    git(root, "init", "-q")
    repo = _scan(monkeypatch, tmp_path, str(root))
    assert (repo.get("head", "absent"), repo.get("dirty", "absent")) == (None, None)


def test_a_hook_of_the_checkout_does_not_run_when_status_refreshes_the_index(work, tmp_path, monkeypatch):
    """§8: reading the head runs no hook of the checkout: a `post-index-change` hook, also one `core.hooksPath` names,
    does not run when `git status` rewrites the index after a tracked file's timestamp changed."""
    marker = tmp_path / "ran"
    hooks = tmp_path / "hooks"
    write(hooks, "post-index-change", f"#!/bin/sh\ntouch {marker}\n")
    (hooks / "post-index-change").chmod(0o755)
    git(work, "config", "core.hooksPath", str(hooks))
    os.utime(work / "AGENTS.md", (1_000_000_000, 1_000_000_000))  # git compares whole seconds: a touch in the same second changes nothing
    real = process.git
    monkeypatch.setattr(process, "git", lambda *a, **kw: real(*(x for x in a if x != "--no-optional-locks"), **kw))  # a second guard: status that does write the index
    repo = _scan(monkeypatch, tmp_path, str(work))
    assert (repo.get("head"), repo.get("dirty"), marker.exists()) == (git(work, "rev-parse", "HEAD"), False, False)


def test_reading_the_head_leaves_the_index_of_the_checkout_as_it_is(work):
    """§8: a read-only probe does not rewrite `.git/index` after a tracked file's timestamp changed, so a `git add` or
    `git commit` running at the same time does not fail on `index.lock`."""
    os.utime(work / "AGENTS.md", (1_000_000_000, 1_000_000_000))  # git compares whole seconds: a touch in the same second changes nothing
    index = work / ".git" / "index"
    before = index.read_bytes()
    assert read_head(work) == (git(work, "rev-parse", "HEAD"), False)
    assert index.read_bytes() == before


def test_a_promised_object_is_not_fetched_over_a_transport_of_the_checkout(work, tmp_path, monkeypatch):
    """§8: reading the head runs no program of the checkout: a promisor remote whose `HEAD` commit is missing is not
    fetched from, so the `core.sshCommand` its ssh URL would run does not run, also when the checkout's own
    `protocol.ssh.allow` is `always`, which outranks `protocol.allow`; `head` and `dirty` are null."""
    marker = tmp_path / "ran"
    ssh = tmp_path / "ssh.sh"
    write(tmp_path, "ssh.sh", f"#!/bin/sh\ntouch {marker}\nexit 1\n")
    ssh.chmod(0o755)
    git(work, "config", "core.sshCommand", str(ssh))
    git(work, "config", "remote.origin.url", "ssh://example.invalid/repo.git")
    git(work, "config", "remote.origin.promisor", "true")
    git(work, "config", "extensions.partialClone", "origin")
    git(work, "config", "protocol.ssh.allow", "always")
    commit = git(work, "rev-parse", "HEAD")
    (work / ".git" / "objects" / commit[:2] / commit[2:]).unlink()
    repo = _scan(monkeypatch, tmp_path, str(work))
    assert (repo.get("head", "absent"), repo.get("dirty", "absent"), marker.exists()) == (None, None, False)


@pytest.mark.parametrize("failure", ["missing", "exit", "status-exit", "ls-files-exit"])
def test_a_git_that_fails_for_the_head_leaves_it_null_and_the_scan_succeeds(work, tmp_path, monkeypatch, failure):
    """§8: when git fails (not found, or a non-zero exit as for `dubious ownership`, also of `status` alone) `head` and
    `dirty` are null; the scan itself does not refuse. Only the calls that read the head fail: the listing still runs git."""
    real = process.git
    failing = {"status-exit": ("status",), "ls-files-exit": ("ls-files",)}.get(failure, ("status", "--show-toplevel", "HEAD^{commit}"))

    def flaky(*args, **kwargs):
        if not any(a in args for a in failing):
            return real(*args, **kwargs)
        if failure == "missing":
            raise FileNotFoundError("git")
        return real("-c", "safe.directory=/nonexistent", "rev-parse", "--no-such-option", **kwargs)

    monkeypatch.setattr(process, "git", flaky)
    repo = _scan(monkeypatch, tmp_path, str(work))
    assert (repo.get("head", "absent"), repo.get("dirty", "absent")) == (None, None)


@pytest.mark.parametrize("failing", ["config", "ls-files", "check-attr"])
def test_a_git_that_cannot_say_whether_a_filter_runs_leaves_the_head_null(work, tmp_path, monkeypatch, failing):
    """§8: when git fails to list the configured filters, the tracked paths or their attributes, the probe cannot know
    that no filter runs: `head` is null (the filter is configured, so `git status` could run it)."""
    (tmp_path / "no-config").write_text('[filter "lfs"]\n\tclean = git-lfs clean -- %f\n', encoding="utf-8")
    real = process.git

    def flaky(*args, **kwargs):
        if failing in args and "--stage" not in args:
            return real("-c", "safe.directory=/nonexistent", "rev-parse", "--no-such-option", **kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(process, "git", flaky)
    assert read_head(work) == (None, None)


def test_a_promised_object_is_not_fetched_by_a_remote_helper_the_checkout_names(work, tmp_path, monkeypatch):
    """§8: a remote helper of any name (`custom::`), allowed by the checkout's own `protocol.custom.allow`, does not run
    when the `HEAD` commit is missing from a promisor checkout; `head` and `dirty` are null."""
    marker = tmp_path / "ran"
    bin_dir = tmp_path / "bin"
    write(bin_dir, "git-remote-custom", f"#!/bin/sh\ntouch {marker}\nexit 1\n")
    (bin_dir / "git-remote-custom").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    git(work, "config", "remote.origin.url", "custom::example")
    git(work, "config", "remote.origin.promisor", "true")
    git(work, "config", "extensions.partialClone", "origin")
    git(work, "config", "protocol.custom.allow", "always")
    commit = git(work, "rev-parse", "HEAD")
    (work / ".git" / "objects" / commit[:2] / commit[2:]).unlink()
    assert (read_head(work), marker.exists()) == ((None, None), False)


def test_a_checkout_with_a_content_filter_has_no_head_and_runs_no_filter(work, tmp_path, monkeypatch):
    """§8: `head` and `dirty` are null for a checkout that configures a content filter: `git status` would run it."""
    marker = tmp_path / "ran"
    write(work, ".gitattributes", "*.md filter=spy\n")
    git(work, "config", "filter.spy.clean", f"touch {marker}; cat")
    write(work, "AGENTS.md", NOTES.replace("Build", "Guild"))  # same size: git runs the clean filter to tell if it changed
    repo = _scan(monkeypatch, tmp_path, str(work))
    assert (repo.get("head", "absent"), repo.get("dirty", "absent"), marker.exists()) == (None, None, False)


def test_a_filter_of_the_users_config_that_no_attribute_names_keeps_the_head(work, tmp_path):
    """§8: `head` is null only when a tracked path names a configured filter: `git lfs install` writes `filter.lfs.*`
    to the global config, and a repository with no `filter` attribute keeps its head."""
    (tmp_path / "no-config").write_text('[filter "lfs"]\n\tclean = git-lfs clean -- %f\n\tprocess = git-lfs filter-process\n', encoding="utf-8")
    write(work, ".gitattributes", "*.md text\n*.bin filter=other\n")
    git(work, "add", ".gitattributes")
    git(work, "commit", "-qm", "attributes")
    assert read_head(work) == (git(work, "rev-parse", "HEAD"), False)


def test_a_filter_of_the_users_config_that_a_tracked_path_names_gives_no_head(work, tmp_path):
    """§8: the same global `filter.lfs.*` with a `filter=lfs` attribute on a tracked file is a filter `git status` runs."""
    (tmp_path / "no-config").write_text('[filter "lfs"]\n\tclean = git-lfs clean -- %f\n', encoding="utf-8")
    write(work, ".gitattributes", "*.md filter=lfs\n")
    git(work, "add", ".gitattributes")
    git(work, "commit", "-qm", "attributes")
    assert read_head(work) == (None, None)


@pytest.mark.parametrize("ignore", [None, "all"])
def test_a_checkout_with_a_submodule_has_no_head_whatever_its_ignore_setting(work, tmp_path, monkeypatch, ignore):
    """§8: `head` and `dirty` are null for a checkout that tracks a submodule, also one set to `ignore=all`, which
    would hide a submodule at another commit: `dirty` is never false for it."""
    inner = tmp_path / "inner"
    write(inner, "a.txt", "a\n")
    git(inner, "init", "-q")
    git(inner, "add", "-A")
    git(inner, "commit", "-qm", "inner")
    git(work, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(inner), "mod")
    git(work, "commit", "-qm", "add submodule")
    if ignore:
        git(work, "config", "submodule.mod.ignore", ignore)
    write(work / "mod", "b.txt", "b\n")
    git(work / "mod", "add", "-A")
    git(work / "mod", "commit", "-qm", "moved")
    repo = _scan(monkeypatch, tmp_path, str(work))
    assert (repo.get("head", "absent"), repo.get("dirty", "absent")) == (None, None)


def test_a_clean_top_level_whose_name_ends_in_a_space_keeps_its_head(tmp_path, monkeypatch):
    """§8: the directory name is compared as git prints it, minus the line end only: `work ` is a top level."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    root = _tree(tmp_path / "work ")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    assert read_head(root) == (git(root, "rev-parse", "HEAD"), False)


def test_an_out_dir_inside_the_tree_does_not_make_a_clean_tree_dirty(work, tmp_path, monkeypatch):
    """§8: `head` and `dirty` describe the tree as the scan opened it, not with the run directory the scan writes."""
    repo = _scan(monkeypatch, tmp_path, str(work), "--out-dir", str(work / "scan-run"))
    assert (work / "scan-run" / "run.json").is_file()
    assert (repo.get("head"), repo.get("dirty")) == (git(work, "rev-parse", "HEAD"), False)


def test_a_repository_with_another_object_format_has_no_head(tmp_path, monkeypatch):
    """§8: `head` is a 40-hex commit as the schema has it: a sha256 repository (64 hex) gives null, not a report that
    fails its own schema."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    root = _tree(tmp_path / "sha256")
    try:
        git(root, "init", "-q", "--object-format=sha256")
    except subprocess.CalledProcessError:
        pytest.skip("this git has no sha256 repositories")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    repo = _scan(monkeypatch, tmp_path, str(root))
    assert (repo.get("head", "absent"), repo.get("dirty", "absent")) == (None, None)


def test_the_head_of_a_working_tree_is_read_once_and_any_other_tree_has_none(work, monkeypatch):
    """§8: a tree is read on first use and then kept, so a later change to it cannot alter the report; a commit has no head."""
    tree = WorkTree(work)
    first = head_of(tree)
    monkeypatch.setattr(process, "git", lambda *a, **kw: pytest.fail("git ran a second time"))
    assert (head_of(tree), head_of(object())) == (first, (None, None))
    assert first == (git(work, "rev-parse", "HEAD"), False)


def test_json_summary_names_the_short_head_with_dirty_and_report_summary_prints_it(work, tmp_path, monkeypatch, capsys):
    """§8: the `repo scan --json` summary has `head`, the first 12 hex, `+dirty` for a dirty tree; `report summary` prints it."""
    full = git(work, "rev-parse", "HEAD")
    docs = []
    for i, dirty in enumerate((False, True)):
        if dirty:
            write(work, "new.txt", "x\n")
        monkeypatch.setattr("sys.argv", ["dokimi", "repo", "scan", str(work), "--json"])
        cli.main()
        docs.append(json.loads(capsys.readouterr().out))
        (tmp_path / f"scan{i}.json").write_text(json.dumps(docs[-1]), encoding="utf-8")
    assert [d["summary"].get("head") for d in docs] == [full[:12], full[:12] + "+dirty"]
    monkeypatch.setattr("sys.argv", ["dokimi", "report", "summary", str(tmp_path / "scan1.json")])
    cli.main()
    assert re.search(rf"\b{full[:12]}\+dirty\b", capsys.readouterr().out)


def test_json_summary_of_a_pinned_scan_has_no_head(work, monkeypatch, capsys):
    """§8: a report of a pinned source has no `head`, so its summary has no such key."""
    monkeypatch.setattr("sys.argv", ["dokimi", "repo", "scan", f"{work}@HEAD", "--json"])
    cli.main()
    assert "head" not in json.loads(capsys.readouterr().out)["summary"]


FIXTURE = Path(__file__).parent / "fixtures" / "artifacts" / "repo_readiness.v1.json"


def _fixture_with(**repo_keys) -> dict:
    doc = json.loads(FIXTURE.read_text(encoding="utf-8"))
    doc["repo"].update(repo_keys)
    return doc


def test_the_schema_takes_head_and_dirty_and_reports_without_them(work, tmp_path, monkeypatch):
    """§8: `head` and `dirty` widen `repo_readiness.v1` in place: the old fixture has neither and still validates."""
    old = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert "head" not in old["repo"] and "dirty" not in old["repo"]
    validate_artifact("repo_readiness", old)
    validate_artifact("repo_readiness", _fixture_with(head="a" * 40, dirty=True))
    validate_artifact("repo_readiness", _fixture_with(head=None, dirty=None))
    assert _scan(monkeypatch, tmp_path, str(work)).get("head")  # a normal writer's file validated on load


@pytest.mark.parametrize("keys", [{"head": "abc"}, {"head": 12}, {"head": "A" * 40}, {"head": "a" * 40 + "\n"},
                                  {"dirty": "yes"}, {"dirty": 1}])
def test_the_schema_refuses_a_head_or_dirty_of_the_wrong_shape(keys):
    """§8: `head` is a 40-hex commit or null and `dirty` a boolean or null."""
    with pytest.raises(ArtifactValidationError):
        validate_artifact("repo_readiness", _fixture_with(**keys))


def test_a_receipt_still_refuses_a_probe_of_a_working_tree_that_has_a_head():
    """§8: the receipt check reads `sha`, not `head`: a probe of a working tree stays refused."""
    reach = {"repo": {"id": "toy", "tree": "toy", "sha": None, "head": "c" * 40, "dirty": False}}
    with pytest.raises(ReachError, match="pinned"):
        check_receipt_provenance(reach, "c" * 40)
