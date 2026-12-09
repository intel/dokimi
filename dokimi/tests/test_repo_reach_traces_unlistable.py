# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1633: `repo reach` names a traces directory it cannot list and exits 1, as `repo skill-reach` does, where
it ended in a PermissionError traceback and exit 5 (docs/repo-evaluation-contract.md, "repo reach")."""

from __future__ import annotations

import errno
import os

from dokimi.cli import build_parser
from tests.cli_refusal import refusal
from tests.test_repo_reach import _profile, _repo
from tests.unlistable_dir import unlistable


def _args(tmp_path, out):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return build_parser().parse_args(
        ["repo", "reach", str(_repo(tmp_path)), "--manifest", "evals/repo-eval.yaml", "--harness",
         str(_profile(tmp_path)), "--model", "m", "--out-dir", str(out), "--work-dir", str(work),
         "--scenarios", "root"])


def test_a_traces_directory_that_cannot_be_listed_is_named_and_exits_1(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_MODE", "ok")
    out = tmp_path / "o"
    traces = out / "traces"
    traces.mkdir(parents=True)
    args = _args(tmp_path, out)

    with unlistable(traces), refusal() as exc:
        args.func(args)

    assert exc.code == 1
    assert f"✗ cannot list {traces}: {os.strerror(errno.EACCES)}" in capsys.readouterr().err


def test_a_listable_traces_directory_loses_the_trace_files_of_an_earlier_run_only(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_MODE", "ok")
    out = tmp_path / "o"
    traces = out / "traces"
    traces.mkdir(parents=True)
    (traces / "00-old.stdout").write_text("old", encoding="utf-8")
    (traces / "notes.txt").write_text("keep", encoding="utf-8")

    args = _args(tmp_path, out)
    args.func(args)

    capsys.readouterr()
    assert not (traces / "00-old.stdout").exists()
    assert (traces / "notes.txt").read_text(encoding="utf-8") == "keep"
