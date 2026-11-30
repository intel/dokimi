# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`repo hits judge` and `repo hits sheet` refuse a batch whose exported eval content has a directory they cannot list.

The task directory is found by walking ``<batch>/_eval/content``: a task under a directory that cannot be listed is
not a missing task (#1364).
"""

from __future__ import annotations

import errno
import os
import shutil

import pytest

from dokimi import llm
from dokimi.repos.hits_judge import read_pairs
from tests.test_repo_hits_judge import JUDGE, _batch, _run


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root lists a mode 111 directory")
@pytest.mark.parametrize("argv", [["judge", "--judge", JUDGE], ["sheet", "--out", "sheet.json"]])
def test_a_task_under_a_directory_that_cannot_be_listed_is_refused_not_reported_missing(tmp_path, capsys, argv):
    batch = _batch(tmp_path)
    tasks = batch / "_eval" / "content" / "tasks"
    tasks.chmod(0o111)
    argv = [a if a != "sheet.json" else str(tmp_path / "sheet.json") for a in argv]
    try:
        with llm.use_adapter(llm.FakeAdapter()) as fake:  # an unscripted call fails the test
            code, out, err = _run(capsys, argv[0], str(batch), *argv[1:])
    finally:
        tasks.chmod(0o755)
    assert (code, out, fake.requests) == (2, "", [])
    assert err.startswith(f"Error: cannot list {tasks}: {os.strerror(errno.EACCES)}"), err
    assert "no directory of task" not in err
    assert not (tmp_path / "sheet.json").exists()


def test_a_batch_with_no_exported_eval_content_reports_each_task_as_missing(tmp_path):
    batch = _batch(tmp_path)
    shutil.rmtree(batch / "_eval")
    _, pairs = read_pairs(batch)
    assert pairs and all(p.problem and "no directory of task" in p.problem for p in pairs)
