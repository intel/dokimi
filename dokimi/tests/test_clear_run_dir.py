# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""clear_run_dir makes a directory the previous run left unlistable searchable before it removes the tree."""

from __future__ import annotations

import os
import stat

import pytest

from dokimi.harnesses.command import clear_run_dir


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs POSIX modes that bind"
)
@pytest.mark.parametrize("mode", [0o111, 0o555, 0o000])
@pytest.mark.parametrize("nested", [False, True])
def test_clear_run_dir_clears_a_dir_the_run_left_unlistable(tmp_path, mode, nested):
    cell = tmp_path / "cell"
    run = cell / "run" if nested else cell
    deep = run / "sub" / "deep"
    deep.mkdir(parents=True)
    (deep / "reward.txt").write_text("1.0")
    deep.chmod(mode)
    (run / "sub").chmod(mode)
    try:
        clear_run_dir(run)
        assert not run.exists()
    finally:
        for left in (run / "sub", deep):
            if left.exists():
                left.chmod(0o755)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs POSIX modes that bind"
)
def test_clear_run_dir_repair_does_not_follow_a_link_out_of_the_run_dir(tmp_path):
    outside = tmp_path / "outside"
    (outside / "inner").mkdir(parents=True)
    (outside / "inner").chmod(0o000)
    cell = tmp_path / "cell"
    (cell / "sub").mkdir(parents=True)
    (cell / "sub" / "link").symlink_to(outside)
    (cell / "sub").chmod(0o555)
    try:
        clear_run_dir(cell)
        assert not cell.exists()
        assert stat.S_IMODE((outside / "inner").stat().st_mode) == 0o000
    finally:
        (outside / "inner").chmod(0o755)
