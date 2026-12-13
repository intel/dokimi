# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A passed gate of ``repo budget``, ``repo inspect`` and ``eval check --schema-only`` carries verdict ``pass`` (#1710).

The ``cli_output.v1`` document of a gate that passed says so, so ``report summary`` reads ``pass``, not
``report_only``. Without a gate flag the verdict stays null; a failed gate keeps ``status: failed`` and a null verdict.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from dokimi.commands.repo import cmd_repo_budget, cmd_repo_inspect, cmd_repo_validate
from dokimi.report.summary import render, render_markdown, summarize
from repo_eval_fixture import cli_parser
from tests.cli_refusal import refusal
from tests.test_repo_bases import MANIFEST, _task, _write
from tests.test_repo_environment import _repo


_COMMANDS = {"budget": cmd_repo_budget, "inspect": cmd_repo_inspect, "eval": cmd_repo_validate}


def _run(argv: list[str], tmp_path: Path) -> tuple[int, dict[str, Any], dict[str, Any], str]:
    """(exit code, the document, its ``report summary`` check row, the summary's Markdown) of one in-process run.

    ``eval check --schema-only`` is `cmd_repo_validate` itself: `cmd_eval_check` only routes to it.
    """
    args = cli_parser().parse_args(argv)
    command = _COMMANDS[argv[1] if argv[0] == "repo" else argv[0]]
    with refusal() as outcome:
        command(args)
    doc = json.loads(outcome.out)
    path = tmp_path / "doc.json"
    path.write_text(outcome.out, encoding="utf-8")
    summary = summarize([str(path)])
    return outcome.code, doc, summary["checks"][0], render_markdown(summary)


def _budget_tree(root: Path, *, warns: bool) -> str:
    root.mkdir()
    (root / "AGENTS.md").write_text("a" * 10, encoding="utf-8")
    if warns:  # a root CLAUDE.md turns the AGENTS.md off: a warning
        (root / "CLAUDE.md").write_text("c" * 20, encoding="utf-8")
    return str(root)


def _inspect_tree(root: Path, *, errors: bool) -> str:
    # a bare AGENTS.md and an unknown runner: a warning, no error; without AGENTS.md the missing test command is an error
    _repo(root, {"src/a.py": "x = 1\n"} if errors else {"AGENTS.md": "x", "Gemfile": "gem 'rake'\n", "spec/a_spec.rb": "x"})
    return str(root)


def _eval_tree(root: Path, *, defect: str | None) -> str:
    _write(root, "AGENTS.md", "# guidance\n")
    if defect != "warning":  # the glob matching nothing is a warning
        _write(root, ".github/instructions/c.md", "rules\n")
    _write(root, "CONTRIBUTING.md", "contrib\n")
    _write(root, "dev/evals/Dockerfile", "FROM scratch\n")
    _write(root, "dev/evals/repo-eval.yaml", yaml.safe_dump(MANIFEST))
    _task(root, "fix_one", "0" * 40)
    if defect == "error":
        _write(root, "dev/evals/tasks/fix_bad/task.json", "{")
    return str(root)


def _eval_argv(source: str, *extra: str) -> list[str]:
    return ["eval", "check", "--schema-only", source, "--manifest", "dev/evals/repo-eval.yaml", "--json", *extra]


def test_a_passed_budget_gate_carries_pass(tmp_path):
    source = _budget_tree(tmp_path / "t", warns=False)
    code, doc, row, markdown = _run(["repo", "budget", source, "--json", "--fail-on", "warn"], tmp_path)
    assert (code, doc["status"], doc["verdict"], doc["reason"]) == (0, "complete", "pass", None)
    assert doc["data"]["warnings"] == []
    assert row["state"] == "pass" and "## dokimi summary: pass" in markdown


def test_budget_without_a_gate_flag_stays_report_only(tmp_path):
    source = _budget_tree(tmp_path / "t", warns=True)
    code, doc, row, _ = _run(["repo", "budget", source, "--json"], tmp_path)
    assert (code, doc["status"], doc["verdict"]) == (0, "complete", None)
    assert row["state"] == "report_only"


def test_budget_without_a_gate_flag_and_without_warnings_stays_report_only(tmp_path):
    source = _budget_tree(tmp_path / "t", warns=False)
    _, doc, row, _ = _run(["repo", "budget", source, "--json"], tmp_path)
    assert doc["verdict"] is None and row["state"] == "report_only"


def test_a_failed_budget_gate_has_no_verdict(tmp_path):
    source = _budget_tree(tmp_path / "t", warns=True)
    code, doc, row, _ = _run(["repo", "budget", source, "--json", "--fail-on", "warn"], tmp_path)
    assert (code, doc["status"], doc["verdict"]) == (1, "failed", None)
    assert row["state"] == "failed"


def test_a_passed_inspect_gate_carries_pass(tmp_path):
    source = _inspect_tree(tmp_path / "t", errors=False)
    code, doc, row, markdown = _run(["repo", "inspect", source, "--json", "--fail-on", "fail"], tmp_path)
    assert (code, doc["status"], doc["verdict"], doc["reason"]) == (0, "complete", "pass", None)
    assert doc["data"]["counts"]["error"] == 0
    assert row["state"] == "pass" and "## dokimi summary: pass" in markdown


def test_an_inspect_warn_gate_that_fails_on_a_warning_has_no_verdict(tmp_path):
    source = _inspect_tree(tmp_path / "t", errors=False)  # a warning, no error: --fail-on fail passes it, warn does not
    code, doc, row, _ = _run(["repo", "inspect", source, "--json", "--fail-on", "warn"], tmp_path)
    assert doc["data"]["counts"]["warning"] >= 1
    assert (code, doc["status"], doc["verdict"], row["state"]) == (1, "failed", None, "failed")


def test_inspect_without_a_gate_flag_stays_report_only(tmp_path):
    source = _inspect_tree(tmp_path / "t", errors=False)
    code, doc, row, _ = _run(["repo", "inspect", source, "--json"], tmp_path)
    assert (code, doc["status"], doc["verdict"]) == (0, "complete", None)
    assert row["state"] == "report_only"


def test_a_failed_inspect_gate_has_no_verdict(tmp_path):
    source = _inspect_tree(tmp_path / "t", errors=True)
    code, doc, row, _ = _run(["repo", "inspect", source, "--json", "--fail-on", "fail"], tmp_path)
    assert (code, doc["status"], doc["verdict"]) == (1, "failed", None)
    assert row["state"] == "failed"


def test_a_passed_eval_check_carries_pass_on_the_document_and_its_subject(tmp_path):
    source = _eval_tree(tmp_path / "t", defect=None)
    code, doc, row, markdown = _run(_eval_argv(source), tmp_path)
    assert (code, doc["status"], doc["verdict"], doc["reason"]) == (0, "complete", "pass", None)
    assert [s["verdict"] for s in doc["subjects"]] == ["pass"]
    assert row["state"] == "pass" and "## dokimi summary: pass" in markdown


def test_eval_check_warning_passes_unless_fail_on_warn(tmp_path):
    source = _eval_tree(tmp_path / "t", defect="warning")
    code, doc, row, _ = _run(_eval_argv(source), tmp_path)
    assert (code, doc["verdict"], doc["subjects"][0]["verdict"], row["state"]) == (0, "pass", "pass", "pass")
    assert doc["data"]["warnings"]


def test_eval_check_that_fails_on_a_warning_has_no_verdict(tmp_path):
    source = _eval_tree(tmp_path / "t", defect="warning")
    code, doc, row, _ = _run(_eval_argv(source, "--fail-on", "warn"), tmp_path)
    assert (code, doc["status"], doc["verdict"], doc["subjects"][0]["verdict"]) == (1, "failed", None, None)
    assert row["state"] == "failed"


def test_eval_check_warning_is_an_error_finding_under_fail_on_warn_only(tmp_path):
    source = _eval_tree(tmp_path / "t", defect="warning")
    levels = {}
    for fail_on in ("warn", "fail"):
        code, doc, _, _ = _run(_eval_argv(source, "--fail-on", fail_on), tmp_path)
        levels[fail_on] = (code, [(f["level"], f["code"], f["file"]) for f in doc["subjects"][0]["findings"]])
    manifest = "dev/evals/repo-eval.yaml"
    assert levels["warn"] == (1, [("error", "validate-warning", manifest)])
    assert levels["fail"] == (0, [("warn", "validate-warning", manifest)])


def test_eval_check_fail_on_warn_annotation_is_an_error_at_the_manifest(tmp_path):
    source = _eval_tree(tmp_path / "t", defect="warning")
    _run(_eval_argv(source, "--fail-on", "warn"), tmp_path)
    annotations = render(summarize([str(tmp_path / "doc.json")]), "annotations")
    assert "::error file=dev/evals/repo-eval.yaml,title=eval check validate-warning::" in annotations
    assert "::warning file=" not in annotations


def test_eval_check_that_fails_on_an_error_has_no_verdict(tmp_path):
    source = _eval_tree(tmp_path / "t", defect="error")
    code, doc, row, _ = _run(_eval_argv(source), tmp_path)
    assert (code, doc["status"], doc["verdict"], doc["subjects"][0]["verdict"]) == (1, "failed", None, None)
    assert row["state"] == "failed"
