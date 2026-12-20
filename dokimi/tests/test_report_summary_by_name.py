# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1715: how ``dokimi.report.summary`` reads the by-name claims of a ``repo scan`` document, and lists them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dokimi.artifacts import schema_errors
from dokimi.report.summary import MAX_LISTED, render, summarize


def _claim(n: int = 1, **over: Any) -> dict[str, Any]:
    c = {"file": "AGENTS.md", "line": n, "claim": f"t{n}.sh", "status": "ok_basename",
         "why": f"bare name; 1 match(es), e.g. scripts/t{n}.sh"}
    c.update(over)
    return c


def _summary(tmp_path: Path, claims: Any, kind: str = "repo scan", data: Any = "claims") -> dict[str, Any]:
    doc = {"schema_version": "cli_output.v1", "kind": kind, "status": "complete", "verdict": None,
           "summary": {}, "data": {"claims": claims} if data == "claims" else data}
    path = tmp_path / "scan.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return summarize([str(path)])


def test_matched_is_the_whole_path_when_the_path_itself_contains_e_g(tmp_path):
    why = "bare name; 1 match(es), e.g. examples/e.g. scripts/test.sh"
    summary = _summary(tmp_path, [_claim(why=why), _claim(2, status="ok_suffix", why=why)])
    assert [n["matched"] for n in summary["checks"][0]["by_name"]] == ["examples/e.g. scripts/test.sh"] * 2
    assert "| `examples/e.g. scripts/test.sh` |" in render(summary, "markdown")


def test_claim_and_matched_show_as_written_inside_their_code_spans(tmp_path):
    summary = _summary(tmp_path, [_claim(claim="a/<name>.py", status="ok_suffix", why="e.g. src/a/<b>|c.py"),
                                  _claim(2, claim="x`y.sh", why="e.g. ``z``.sh\nq")])
    md = render(summary, "markdown")
    assert "| `a/<name>.py` | ok_suffix | `src/a/<b>\\|c.py` |" in md
    assert "| ``x`y.sh`` | ok_basename | ``` ``z``.sh q ``` |" in md


def test_matched_is_the_whole_why_when_it_has_no_e_g(tmp_path):
    summary = _summary(tmp_path, [_claim(why="no example")])
    assert summary["checks"][0]["by_name"][0]["matched"] == "no example"


def test_a_boolean_or_text_line_becomes_null(tmp_path):
    summary = _summary(tmp_path, [_claim(line=True), _claim(2, line="7"), _claim(3, line=4)])
    assert [n["line"] for n in summary["checks"][0]["by_name"]] == [None, None, 4]
    assert schema_errors("report_summary.v1", summary) == []


def test_only_a_repo_scan_document_with_a_claims_list_has_by_name(tmp_path):
    assert "by_name" not in _summary(tmp_path, [_claim()], kind="repo inspect")["checks"][0]
    assert "by_name" not in _summary(tmp_path, [], data=["claims"])["checks"][0]
    assert "by_name" not in _summary(tmp_path, None, data={"claims": None})["checks"][0]
    assert "by_name" not in _summary(tmp_path, None, data={"claims": 3})["checks"][0]


def test_claims_that_are_not_by_name_claims_are_skipped(tmp_path):
    summary = _summary(tmp_path, ["text", _claim(status="ok"), _claim(2)])
    assert [n["claim"] for n in summary["checks"][0]["by_name"]] == ["t2.sh"]


def _listed(tmp_path: Path, count: int) -> str:
    return render(_summary(tmp_path, [_claim(i) for i in range(1, count + 1)]), "markdown")


def test_the_list_is_cut_after_max_listed_rows_with_a_count_of_the_rest(tmp_path):
    md = _listed(tmp_path, MAX_LISTED + 1)
    assert md.count("| ok_basename |") == MAX_LISTED
    assert "\n\n1 more in the JSON summary\n" in md


def test_a_list_of_exactly_max_listed_rows_is_not_cut(tmp_path):
    md = _listed(tmp_path, MAX_LISTED)
    assert md.count("| ok_basename |") == MAX_LISTED
    assert "more in the JSON summary" not in md


def test_the_details_block_is_closed_after_a_blank_line(tmp_path):
    assert _listed(tmp_path, 1).endswith("\n\n</details>\n")


def _heading(md: str) -> str:
    return next(line for line in md.splitlines() if line.startswith("<summary>"))


def test_without_a_baseline_the_heading_says_the_gate_cannot_see_them_moved(tmp_path):
    """#2108 (was #2069), contract: the `ok_basename` item of `repo scan`, its heading sentence."""
    assert _heading(_listed(tmp_path, 1)).endswith(
        "resolve by name, not from the repository root (the gate cannot see them moved)</summary>")


def test_with_a_baseline_the_heading_says_what_the_gate_fails(tmp_path):
    data = {"claims": [_claim()], "counts": {"ok": 1, "unresolved": 0, "fail": 0, "total": 1},
            "baseline": {"source": "base.json", "known": 0, "new": 0, "fixed": 0}}
    md = render(_summary(tmp_path, None, data=data), "markdown")
    assert _heading(md).endswith(
        "resolve by name, not from the repository root (with the baseline, the gate fails one whose file is renamed or "
        "deleted, or whose matched file of several is deleted; one match moved under the same name passes)</summary>")
