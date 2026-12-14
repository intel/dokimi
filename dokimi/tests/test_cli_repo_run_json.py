# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`repo run --json` (#94 F2, W2): one cli_output.v1 document on stdout, the run's own lines on stderr, and the
exit code of the batch table (docs/quickstart.md) kept. A real batch runs against the fake container runner
and the fake harness; the exit mapping is driven by a canned batch summary (no docker, no model)."""

from __future__ import annotations

import json

import pytest

from dokimi.artifacts import schema_errors
from dokimi.repos.container import DockerError
from cli_inprocess import run_main
from repo_eval_fixture import FakeRunner, fake_harness, make_repo


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root, _ = make_repo(tmp_path)
    exe, profile = fake_harness(tmp_path)
    monkeypatch.setattr("dokimi.repos.container.DockerRunner", lambda *a, **k: FakeRunner())
    monkeypatch.setenv("FAKE_ACTION", "fix")
    return {"root": root, "exe": exe, "profile": profile, "out": tmp_path / "runs"}


def _argv(s, *extra, json_flag=True):
    argv = ["repo", "run", f"{s['root']}@HEAD", "--manifest", ".agent-eval/repo-eval.yaml", "--harness",
            str(s["profile"]), "--bin", str(s["exe"]), "--model", "m-1", "--name", "b1", "--out-dir", str(s["out"]),
            "--cache-root", str(s["out"] / "caches"), "--agent-network", "host", *extra]
    return [*argv, "--json"] if json_flag else argv


def _summary(**over):
    base = {"cells": 1, "ran": 1, "skipped": 0, "errors": [], "budget_stopped": 0, "unsupported": 0,
            "unsupported_tasks": {}, "probe_failed": [], "spent_usd": 0.25, "batch_spent_usd": 0.25}
    return {**base, **over}


def _canned(monkeypatch, summary=None, raises=None):
    def fake_run_batch(*args, **kwargs):
        if raises is not None:
            raise raises
        return summary

    monkeypatch.setattr("dokimi.repos.runner.run_batch", fake_run_batch)


def _document(res) -> dict:
    doc = json.loads(res.stdout)  # stdout holds the one document and nothing else
    assert schema_errors("cli_output.v1", doc) == []
    return doc


def test_a_json_run_prints_one_document_and_its_lines_go_to_stderr(setup):
    res = run_main(_argv(setup, "--arm", "guidance:none", "--task", "fix_add"))
    assert res.returncode == 0
    doc = _document(res)
    assert doc["kind"] == "repo run" and doc["status"] == "complete" and doc["verdict"] == "pass"
    assert doc["data"]["ran"] == 1 and doc["data"]["errors"] == []
    assert doc["artifacts"]["batch_dir"].endswith("/b1")
    assert doc["cost"]["cap_usd"] is None and doc["error"] is None
    assert "1 ran, 0 already done" in res.stderr


def test_without_json_the_human_output_is_unchanged(setup):
    res = run_main(_argv(setup, "--arm", "guidance:none", "--task", "fix_add", json_flag=False))
    assert res.returncode == 0
    assert "1 ran, 0 already done" in res.stdout
    assert not res.stdout.lstrip().startswith("{")


def test_a_budget_stop_after_finished_cells_is_budget_stopped_with_exit_3(setup):
    # the first invocation runs the raw cell and spends the batch cap; the rerun keeps that cell and starts none
    capped = ["--max-usd-per-cell", "0.5", "--max-usd", "0.01"]
    run_main(_argv(setup, "--arm", "guidance:raw", "--task", "fix_add", *capped, json_flag=False))
    res = run_main(_argv(setup, "--arm", "guidance:raw", "--arm", "guidance:none", "--task", "fix_add", *capped))
    assert res.returncode == 3
    doc = _document(res)
    assert doc["status"] == "budget_stopped" and doc["verdict"] == "inconclusive"
    assert doc["limits"] and doc["limits"][0]["code"] == "max_usd"
    assert doc["cost"]["cap_usd"] == 0.01 and doc["cost"]["remaining_usd"] == 0.0
    assert doc["data"]["budget_stopped"] == 1 and doc["data"]["skipped"] == 1


def test_a_usage_error_prints_the_input_document_with_the_help_step_and_exits_2(setup):
    res = run_main(["repo", "run", "src", "--json"])  # --arm, --model and --name are required
    assert res.returncode == 2
    doc = _document(res)
    assert doc["kind"] == "repo run" and doc["status"] == "failed" and doc["error"]["code"] == "input"
    assert doc["next"] and doc["next"][0]["argv"][-1] == "--help" and "run" in doc["next"][0]["argv"]


def test_an_infra_crash_of_a_cell_exits_5_as_infra_error(setup, monkeypatch):
    _canned(monkeypatch, _summary(ran=0, errors=[{"cell": "fix_add__guidance-none__m-1__1", "error": "docker died",
                                                  "infra": True}]))
    res = run_main(_argv(setup, "--arm", "guidance:none", "--task", "fix_add"))
    assert res.returncode == 5
    doc = _document(res)
    assert doc["verdict"] == "infra_error" and doc["status"] == "failed"
    assert doc["error"]["code"] == "infra" and doc["error"]["retryable"] is True
    assert "docker died" in doc["error"]["message"]


def test_a_docker_failure_before_the_batch_exits_5_with_its_message(setup, monkeypatch):
    _canned(monkeypatch, raises=DockerError("the docker daemon is not running"))
    res = run_main(_argv(setup, "--arm", "guidance:none", "--task", "fix_add"))
    assert res.returncode == 5
    doc = _document(res)
    assert doc["verdict"] == "infra_error" and doc["data"] is None
    assert doc["error"]["message"] == "the docker daemon is not running"


def test_a_resume_stopped_before_its_summary_reports_what_earlier_runs_spent(setup, monkeypatch):
    spend = setup["out"] / "b1" / "_eval" / "spend.json"
    spend.parent.mkdir(parents=True)
    spend.write_text('{"spent_usd": 0.75}', encoding="utf-8")
    _canned(monkeypatch, raises=DockerError("the docker daemon is not running"))
    res = run_main(_argv(setup, "--arm", "guidance:none", "--task", "fix_add", "--max-usd", "1"))
    assert res.returncode == 5
    cost = _document(res)["cost"]
    assert cost["spent_usd"] == 0.75 and cost["remaining_usd"] == 0.25


def test_a_batch_spend_that_cannot_be_read_states_no_remainder(setup):
    spend = setup["out"] / "b1" / "_eval" / "spend.json"
    spend.parent.mkdir(parents=True)
    spend.write_text("not json", encoding="utf-8")
    res = run_main(_argv(setup, "--arm", "guidance:none", "--task", "fix_add", "--max-usd", "1"))
    assert res.returncode == 1
    doc = _document(res)
    assert doc["verdict"] == "invalid" and "cannot read the batch spend" in doc["reason"]
    assert doc["cost"]["cap_usd"] == 1.0 and doc["cost"]["remaining_usd"] is None


def test_a_crashed_cell_that_is_not_infra_exits_1_as_fail(setup, monkeypatch):
    _canned(monkeypatch, _summary(errors=[{"cell": "c1", "error": "bad grade", "infra": False}]))
    res = run_main(_argv(setup, "--arm", "guidance:none", "--task", "fix_add"))
    assert res.returncode == 1
    doc = _document(res)
    assert doc["verdict"] == "fail" and doc["status"] == "partial" and doc["error"] is None
    assert doc["reason"] == "1 cell(s) crashed"
    assert doc["summary"]["batch"] == "b1"


def test_a_batch_with_no_result_exits_1_as_fail(setup, monkeypatch):
    _canned(monkeypatch, _summary(ran=0, cells=2, unsupported=2))
    res = run_main(_argv(setup, "--arm", "guidance:none", "--task", "fix_add"))
    assert res.returncode == 1
    doc = _document(res)
    assert doc["verdict"] == "fail" and doc["status"] == "failed"
    assert doc["reason"] == "no cell has a result"
