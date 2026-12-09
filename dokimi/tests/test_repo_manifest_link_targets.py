# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval check` and `repo scan` over a Dockerfile, grader data file or manifest that links out of the repository
or to nothing (#1300)."""

from __future__ import annotations

import pytest

from dokimi.repos import GitTree, WorkTree, check_repo, load_manifest
from repo_eval_fixture import cli_parser
from tests.cli_refusal import refusal
from tests.test_repo_manifest import _git_commit, _repo, _task, _write


@pytest.mark.parametrize("rev", [False, True], ids=["tree", "at-head"])
@pytest.mark.parametrize("what", ["dockerfile", "data-file"])
def test_a_dockerfile_or_data_file_link_out_of_the_repo_is_refused_not_raised(tmp_path, what, rev):
    # is_file follows the last link, so a link out of the repository raised SourceArgumentError out of check_repo;
    # it is refused, as a patch link is (#1275)
    root = _repo(tmp_path)
    if what == "dockerfile":
        (root / "dev/evals/Dockerfile").unlink()
        link = root / "dev/evals/Dockerfile"
    else:
        _task(root, "bad", grader="dokimi:graph_enum")
        link = root / "dev/evals/tasks/bad/gold.json"
    try:
        link.symlink_to("/etc/passwd")
    except OSError:
        pytest.skip("this file system cannot hold a symlink")
    if rev:
        _git_commit(root)
    tree = GitTree(root, "HEAD") if rev else WorkTree(root)
    report = check_repo(tree, load_manifest(tree, "dev/evals/repo-eval.yaml"))
    needle = "image/dockerfile 'dev/evals/Dockerfile': " if what == "dockerfile" else "gold file 'gold.json': "
    assert any(needle in e and "escapes the repository" in e for e in report.errors), report.errors
    assert report.refused


@pytest.mark.parametrize("rev", [False, True], ids=["tree", "at-head"])
def test_scan_with_a_dangling_manifest_link_is_an_error_not_a_default_scan(tmp_path, capsys, rev):
    # is_file follows the last link, so a manifest linked to nothing read as no manifest
    root = tmp_path / "plain"
    _write(root, "AGENTS.md", "# guidance\n")
    link = root / ".agent-eval/repo-eval.yaml"
    link.parent.mkdir()
    try:
        link.symlink_to("nowhere")
    except OSError:
        pytest.skip("this file system cannot hold a symlink")
    if rev:
        _git_commit(root)
    args = cli_parser().parse_args(["repo", "scan", f"{root}@HEAD" if rev else str(root)])
    with refusal() as exc:
        args.func(args)
    assert exc.code == 2
    err = capsys.readouterr().err
    assert "no .agent-eval/repo-eval.yaml" not in err
    assert "links to nothing: .agent-eval/nowhere" in err and "manifest not found" not in err, err


def test_a_failed_read_of_a_link_is_not_reported_as_a_missing_file():
    # a plain SourceError (git show failed, origin unavailable) is operational: it propagates, as for task.json
    from dokimi.repos import manifest
    from dokimi.repos.source import SourceError

    class _Tree:
        def is_file(self, path):
            raise SourceError("git show failed: origin unavailable")

    with pytest.raises(SourceError, match="origin unavailable"):
        manifest._file_problem(_Tree(), "x", "image/dockerfile", "x", None)


@pytest.mark.parametrize("rev", [False, True], ids=["tree", "at-head"])
@pytest.mark.parametrize("case", ["oracle-file", "dangling-oracle", "dangling-direct", "missing"])
def test_hidden_build_file_oracle_fallback_preserves_link_diagnostics(tmp_path, rev, case):
    from dokimi.repos.manifest import _hidden_file_problem

    root = _repo(tmp_path)
    task = "dev/evals/tasks/build"
    hidden = root / task / "hidden"
    hidden.mkdir(parents=True)
    if case in {"oracle-file", "dangling-direct"}:
        (hidden / "BUILD.oracle").write_text("# test build file\n", encoding="utf-8")
    if case in {"dangling-oracle", "dangling-direct"}:
        link = hidden / ("BUILD.oracle" if case == "dangling-oracle" else "BUILD")
        try:
            link.symlink_to("absent")
        except OSError:
            pytest.skip("this file system cannot hold a symlink")
    if rev:
        _git_commit(root)
    tree = GitTree(root, "HEAD") if rev else WorkTree(root)
    expected = {
        "oracle-file": None,
        "dangling-oracle": "hidden file is a symbolic link: hidden/BUILD",
        "dangling-direct": "hidden file is a symbolic link: hidden/BUILD",
        "missing": "hidden file does not exist: hidden/BUILD",
    }
    assert _hidden_file_problem(tree, task, "BUILD") == expected[case]
