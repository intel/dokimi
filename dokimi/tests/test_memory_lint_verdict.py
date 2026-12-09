# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A passed ``memory lint --json`` carries verdict ``pass`` (#1722); a failed run keeps a null verdict.

Without the verdict ``report summary`` read a passed run as ``report_only``, as it did for ``repo budget`` (#1710).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dokimi.report.summary import render_markdown, summarize
from tests.cli_inprocess import run_main


def _store(root: Path, *, warns: bool = False, fails: bool = False) -> str:
    root.mkdir()
    (root / "MEMORY.md").write_text("- [Gone](gone.md)\n" if fails else "", encoding="utf-8")
    if warns:  # a top-level file the index never links: an index-orphan warning
        (root / "a.md").write_text("---\nname: a\ndescription: about a\ntype: project\n---\n\nfact\n", encoding="utf-8")
    return str(root)


def _lint(source: str, fail_on: str, tmp_path: Path) -> tuple[int, dict[str, Any], dict[str, Any], str]:
    """(exit code, the document, its ``report summary`` check row, the summary's Markdown)."""
    out = run_main(["memory", "lint", source, "--json", "--fail-on", fail_on])
    path = tmp_path / "doc.json"
    path.write_text(out.stdout, encoding="utf-8")
    summary = summarize([str(path)])
    return out.returncode, json.loads(out.stdout), summary["checks"][0], render_markdown(summary)


def test_a_clean_store_passes_under_either_gate(tmp_path):
    source = _store(tmp_path / "m")
    for fail_on in ("warn", "fail"):
        code, doc, row, markdown = _lint(source, fail_on, tmp_path)
        assert (code, doc["status"], doc["verdict"], doc["reason"]) == (0, "complete", "pass", None)
        assert doc["data"]["counts"] == {"fail": 0, "warn": 0, "note": 0}
        assert row["state"] == "pass" and "## dokimi summary: pass" in markdown


def test_a_warning_passes_under_fail_on_fail(tmp_path):
    source = _store(tmp_path / "m", warns=True)
    code, doc, row, _ = _lint(source, "fail", tmp_path)
    assert doc["data"]["counts"]["warn"] >= 1
    assert (code, doc["status"], doc["verdict"], row["state"]) == (0, "complete", "pass", "pass")


def test_a_warning_has_no_verdict_under_fail_on_warn(tmp_path):
    source = _store(tmp_path / "m", warns=True)
    code, doc, row, _ = _lint(source, "warn", tmp_path)
    assert (code, doc["status"], doc["verdict"], row["state"]) == (1, "failed", None, "failed")


def test_a_failing_run_has_no_verdict(tmp_path):
    source = _store(tmp_path / "m", fails=True)
    code, doc, row, _ = _lint(source, "fail", tmp_path)
    assert doc["data"]["counts"]["fail"] >= 1
    assert (code, doc["status"], doc["verdict"], row["state"]) == (1, "failed", None, "failed")
