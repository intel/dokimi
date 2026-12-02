# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval check` over a Dockerfile or grader data file that links out of the repository (#1300)."""

from __future__ import annotations

import pytest

from dokimi.repos import GitTree, WorkTree, check_repo, load_manifest
from tests.test_repo_manifest import _git_commit, _repo, _task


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

