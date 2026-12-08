# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`runs export` names a directory of the run it cannot list (#1618): a file in it is not silently
missing from the left-out count (docs/runs.md, "Moving a run")."""

from __future__ import annotations

from pathlib import Path

from dokimi.runs import bundle
from tests.test_runs_bundle import RUN, _run, src  # noqa: F401  (src is a fixture)
from tests.test_unlistable_sites import unlistable


def test_export_names_a_directory_of_the_run_it_cannot_list(src, monkeypatch, capsysbinary):  # noqa: F811
    (src / "nightly-7" / "extra").mkdir()
    (src / "nightly-7" / "extra" / "f.txt").write_text("hi\n", encoding="utf-8")
    code, listable, err = _run(monkeypatch, capsysbinary, "export", RUN)
    assert code == 0
    assert err.splitlines()[1:] == [
        "left out: 1 file in the run directory that run.json does not list (first: nightly-7/extra/f.txt)"]

    with unlistable(src / "nightly-7" / "extra"):
        code, out, err = _run(monkeypatch, capsysbinary, "export", RUN)

    assert code == 0
    assert err.splitlines()[1:] == [
        "left out: 1 directory in the run directory that cannot be listed (first: nightly-7/extra)"]
    assert out == listable


def test_export_counts_the_directories_of_the_run_it_cannot_list(src, monkeypatch, capsysbinary):  # noqa: F811
    for name in ("a", "b"):
        (src / "nightly-7" / name).mkdir()
    with unlistable(src / "nightly-7" / "a"), unlistable(src / "nightly-7" / "b"):
        found = bundle.collect(src, RUN)
        code, _, err = _run(monkeypatch, capsysbinary, "export", RUN)

    assert found.unreadable == [Path("nightly-7/a"), Path("nightly-7/b")]
    assert (code, err.splitlines()[1:]) == (
        0, ["left out: 2 directories in the run directory that cannot be listed (first: nightly-7/a)"])


def test_export_prints_no_directory_line_when_every_directory_lists(src, monkeypatch, capsysbinary):  # noqa: F811
    (src / "nightly-7" / "extra").mkdir()

    code, _, err = _run(monkeypatch, capsysbinary, "export", RUN)

    assert code == 0
    assert "cannot be listed" not in err
    assert bundle.collect(src, RUN).unreadable == []
