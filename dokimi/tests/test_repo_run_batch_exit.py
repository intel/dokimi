# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The exit code of a `repo run` batch, from its summary (docs/quickstart.md, exit-code table rows 1, 3 and 5)."""

from __future__ import annotations

import pytest

from dokimi.cli import build_parser
from dokimi.commands.repo_run import _exit_of_batch
from repo_eval_fixture import FakeRunner, fake_harness, make_repo


def _summary(**over):
    base = {"ran": 1, "skipped": 0, "errors": [], "budget_stopped": 0, "probe_failed": [], "unsupported": 0, "cells": 2}
    return {**base, **over}


def _code(summary) -> int | None:
    try:
        _exit_of_batch(summary)
    except SystemExit as exc:
        return exc.code
    return None


@pytest.mark.parametrize(("over", "code"), [
    ({}, None),
    ({"budget_stopped": 1}, 3),  # the finished cells keep their results: inconclusive
    ({"budget_stopped": 1, "errors": [{"infra": False}]}, 1),  # a defect outranks an inconclusive result
    ({"budget_stopped": 1, "probe_failed": ["t1"]}, 1),
    ({"budget_stopped": 1, "errors": [{"infra": True}]}, 5),  # an infrastructure crash outranks both
    ({"budget_stopped": 1, "errors": [{"infra": False}, {"infra": True}]}, 5),
    ({"errors": [{"infra": False}]}, 1),
    ({"probe_failed": ["t1"]}, 1),
    ({"ran": 0, "unsupported": 2}, 1),  # no cell has a result
    ({"ran": 0, "budget_stopped": 2}, 1),  # every cell not started: nothing kept, not inconclusive
    ({"ran": 0, "skipped": 1, "budget_stopped": 1}, 3),  # a rerun: the cells done before keep their results
])
def test_exit_of_a_batch(over, code):
    assert _code(_summary(**over)) == code


def test_a_rerun_whose_spent_budget_starts_no_cell_exits_1(tmp_path, monkeypatch, capsys):
    root, _ = make_repo(tmp_path)
    exe, profile = fake_harness(tmp_path)
    monkeypatch.setattr("dokimi.repos.container.DockerRunner", lambda *a, **k: FakeRunner())
    monkeypatch.setenv("FAKE_ACTION", "sleep")
    out = tmp_path / "runs"

    def run(arm):
        argv = ["repo", "run", f"{root}@HEAD", "--manifest", ".agent-eval/repo-eval.yaml", "--harness", str(profile),
                "--bin", str(exe), "--model", "m-1", "--name", "b1", "--out", str(out), "--cache-root",
                str(out / "caches"), "--agent-network", "host", "--arm", arm, "--task", "fix_add", "--timeout", "2",
                "--max-usd-per-cell", "0.5", "--max-usd", "0.01"]
        args = build_parser().parse_args(argv)
        return _exit(args)

    assert run("guidance:raw") is None  # the one cell runs and spends the cap
    assert run("guidance:none") == 1
    assert "0 ran, 0 already done, 0 crashed, 1 not started (batch budget)" in capsys.readouterr().out


def _exit(args) -> int | None:
    try:
        args.func(args)
    except SystemExit as exc:
        return exc.code
    return None
