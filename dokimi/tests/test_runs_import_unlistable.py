# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1634: `runs import` into a run directory that cannot be listed exits 2 and names it, as `rundir.refuse_taken`
does for a run's own directory (docs/run-directories.md); an empty listable one still takes the run."""

from __future__ import annotations

import errno
import os

import pytest

from tests.test_runs_bundle import _export, _import, _tree, dst, src  # noqa: F401  (src and dst are fixtures)
from tests.unlistable_dir import unlistable


def test_import_into_a_target_directory_that_cannot_be_listed_exits_2_and_names_it(
        src, dst, tmp_path, monkeypatch, capsysbinary):  # noqa: F811
    path = _export(monkeypatch, capsysbinary, tmp_path)
    target = dst / "results" / "nightly-7"
    target.mkdir(parents=True)

    with unlistable(target):
        code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert code == 2
    denied = os.strerror(errno.EACCES)
    assert err == f"Error: cannot make run directory results/nightly-7: {denied}\n"  # the root is relative to the cwd


@pytest.mark.parametrize("kind", ["file", "link to an empty directory"])
def test_import_refuses_a_target_that_is_not_a_directory_of_its_own(
        kind, src, dst, tmp_path, monkeypatch, capsysbinary):  # noqa: F811
    path = _export(monkeypatch, capsysbinary, tmp_path)
    target = dst / "results" / "nightly-7"
    target.parent.mkdir(parents=True)
    if kind == "file":
        target.write_text("x", encoding="utf-8")
    else:
        (tmp_path / "empty").mkdir()
        try:
            target.symlink_to(tmp_path / "empty", target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks are not available")

    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert code == 2
    assert "results/nightly-7 already exists: an import never writes into another run's directory" in err


def test_import_into_an_empty_listable_target_directory_writes_the_run(
        src, dst, tmp_path, monkeypatch, capsysbinary):  # noqa: F811
    path = _export(monkeypatch, capsysbinary, tmp_path)
    target = dst / "results" / "nightly-7"
    target.mkdir(parents=True)

    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert (code, err) == (0, "")
    assert _tree(target) == _tree(src / "nightly-7")
