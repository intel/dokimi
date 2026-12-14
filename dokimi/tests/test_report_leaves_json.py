# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``--json`` on the local ``report`` leaves (issue #94 F2): one cli_output.v1 document on stdout.

No leaf here calls a model: each runs on files written by the test, and stdout holds the document alone
(the human lines go to stderr under ``--json``).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from dokimi import cli, cli_output
from dokimi.artifacts import schema_errors

ONE_EVALUATION = json.dumps({"evaluations": [
    {"question_id": "q1", "question_text": "How?", "with_docs": {"aggregate": 80.0},
     "without_docs": {"aggregate": 60.0}, "delta": 20.0}]})


def _scored_run(run_id: str) -> dict:
    """A two-arm run (baseline and one treatment) scored on two questions, for ``report model-compare``."""
    scores = {"baseline": {"aggregate": 5.0}, "skill:demo-skill": {"aggregate": 6.0}}
    return {"baseline_arm": "baseline", "arms": ["baseline", "skill:demo-skill"], "model": run_id,
            "provider": "p", "evaluations": [{"question_id": f"Q{i}", "scores": scores} for i in range(2)]}


def _run(monkeypatch, capsys, *argv: str) -> tuple[int, dict | None, str]:
    """Run the CLI on ``argv``; return (exit code, the parsed stdout document, stderr)."""
    cli_output.reset()
    monkeypatch.setattr(sys, "argv", ["dokimi", *argv])
    code = 0
    try:
        cli.main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (1 if exc.code else 0)
    captured = capsys.readouterr()
    return code, json.loads(captured.out), captured.err


def _eval(tmp_path: Path) -> Path:
    path = tmp_path / "ev.json"
    path.write_text(ONE_EVALUATION, encoding="utf-8")
    return path


def test_report_eval_json_names_the_page_and_its_sidecar(tmp_path, monkeypatch, capsys):
    out = tmp_path / "page.md"
    code, doc, _ = _run(monkeypatch, capsys, "report", "eval", "--product", "P", "--eval", str(_eval(tmp_path)),
                        "--out", str(out), "--json")
    assert code == 0
    assert doc["kind"] == "report eval" and doc["status"] == "complete" and doc["verdict"] is None
    assert schema_errors("cli_output.v1", doc) == []
    qa = tmp_path / "page.qa.json"
    assert doc["artifacts"] == {"out": str(out), "qa_json": str(qa)}
    assert out.is_file() and qa.is_file()
    assert doc["cost"]["calls"] == 0 and doc["next"] == []


def test_report_generate_json_keeps_the_human_lines_off_stdout(tmp_path, monkeypatch, capsys):
    questions = tmp_path / "questions.json"
    questions.write_text('{"questions": []}', encoding="utf-8")
    out = tmp_path / "r.md"
    code, doc, err = _run(monkeypatch, capsys, "report", "generate", "--product", "p", "--eval", str(_eval(tmp_path)),
                          "--questions", str(questions), "--out", str(out), "--json")
    assert code == 0
    assert schema_errors("cli_output.v1", doc) == []
    assert doc["kind"] == "report generate"
    assert doc["data"] == {"out": str(out), "format": "markdown", "evaluations": 1, "questions": 0}
    assert doc["artifacts"] == {"out": str(out)}
    assert "Loaded 1 evaluations" in err and "Generated report" in err  # the human lines go to stderr
    assert out.is_file()


def test_report_model_compare_json_names_the_report_and_its_warnings(tmp_path, monkeypatch, capsys):
    paths = []
    for run_id in ("a", "b"):
        path = tmp_path / f"{run_id}.json"
        path.write_text(json.dumps(_scored_run(run_id)), encoding="utf-8")
        paths.append(str(path))
    out = tmp_path / "cmp.md"
    code, doc, err = _run(monkeypatch, capsys, "report", "model-compare", "--regular-runs", *paths,
                          "--run-ids", "a,b", "--out", str(out), "--json")
    assert code == 0
    assert schema_errors("cli_output.v1", doc) == []
    assert doc["kind"] == "report model-compare"
    assert doc["data"]["out"] == str(out) and doc["data"]["run_ids"] == ["a", "b"]
    assert doc["artifacts"] == {"out": str(out)}
    assert "Loading a (regular)" in err
    assert out.is_file()


def test_report_opportunities_json_carries_the_document_and_no_markdown(tmp_path, monkeypatch, capsys):
    llms = tmp_path / "llms.txt"
    llms.write_text("# Demo\n\n> A short summary.\n", encoding="utf-8")
    code, doc, _ = _run(monkeypatch, capsys, "report", "opportunities", str(llms), "--json")
    assert code == 0
    assert schema_errors("cli_output.v1", doc) == []
    assert doc["kind"] == "report opportunities"
    assert doc["data"]["schema_version"] == "opportunities.v1"
    assert doc["artifacts"] is None and doc["cost"]["calls"] == 0


def test_report_summary_json_merges_documents_into_one(tmp_path, monkeypatch, capsys):
    first = tmp_path / "one.json"
    first.write_text(json.dumps(cli_output.envelope("backends", status="complete")), encoding="utf-8")
    code, doc, _ = _run(monkeypatch, capsys, "report", "summary", str(first), "--json")
    assert code == 0
    assert schema_errors("cli_output.v1", doc) == []
    assert doc["kind"] == "report summary" and doc["data"]["overall"]
    assert doc["artifacts"] is None


def test_report_summary_json_with_out_writes_the_text_and_names_it(tmp_path, monkeypatch, capsys):
    first = tmp_path / "one.json"
    first.write_text(json.dumps(cli_output.envelope("backends", status="complete")), encoding="utf-8")
    out = tmp_path / "summary.md"
    code, doc, _ = _run(monkeypatch, capsys, "report", "summary", str(first), "--out", str(out), "--json")
    assert code == 0
    assert doc["artifacts"] == {"out": str(out)}
    assert out.read_text(encoding="utf-8").startswith("## dokimi summary:")


@pytest.mark.parametrize("leaf", [
    ["report", "summary"],
    ["report", "opportunities"],
])
def test_a_missing_input_exits_2_with_a_document_and_a_help_step(tmp_path, monkeypatch, capsys, leaf):
    code, doc, _ = _run(monkeypatch, capsys, *leaf, str(tmp_path / "missing.json"), "--json")
    assert code == 2
    assert schema_errors("cli_output.v1", doc) == []
    assert doc["status"] == "failed" and doc["error"]["code"] == "input"
    assert [s["argv"] for s in doc["next"]] == [["dokimi", *leaf, "--help"]]
