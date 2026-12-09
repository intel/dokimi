# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`repo compare` hands its --arm and --metric lists to compare() as typed (no batch, no LLM)."""

from __future__ import annotations

from dokimi.commands.repo_run_reports import cmd_repo_compare
from repo_eval_fixture import cli_parser


def _seen(monkeypatch, tmp_path, *extra):
    seen = {}

    def fake_compare(dirs, baseline, arms, model, metrics, **kw):
        seen.update(arms=arms, metrics=metrics)
        return {}

    monkeypatch.setattr("dokimi.repos.compare.compare", fake_compare)
    monkeypatch.setattr("dokimi.repos.compare.format_compare", lambda summary: "")
    args = cli_parser().parse_args(["repo", "compare", str(tmp_path), "--baseline", "guidance:none", *extra])
    assert args.func is cmd_repo_compare
    cmd_repo_compare(args)
    return seen


def test_arms_are_split_on_commas_and_metrics_passed(monkeypatch, tmp_path):
    seen = _seen(monkeypatch, tmp_path, "--arm", "a,b", "--arm", "c,", "--metric", "cost")
    assert seen == {"arms": ["a", "b", "c"], "metrics": ("cost",)}


def test_no_arm_means_every_arm_and_no_metric_an_empty_tuple(monkeypatch, tmp_path):
    assert _seen(monkeypatch, tmp_path) == {"arms": None, "metrics": ()}
