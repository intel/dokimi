# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``memory lint --json`` names each finding at its file and line in ``subjects`` (#1770).

Without them ``report summary --format annotations`` printed only the gate's ``::error`` with no file.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from dokimi.report.summary import render, summarize
from tests.cli_inprocess import run_main

_ENTRY = "---\nname: a\ndescription: about a\ntype: project\n---\n\n{body}\n"


@pytest.fixture(autouse=True)
def _in_tmp(tmp_path, monkeypatch):
    """Run from ``tmp_path``, the checkout the stores sit in."""
    monkeypatch.chdir(tmp_path)


def _store(root: Path, index: str, body: str | None = None) -> str:
    """Create the store at ``root`` and return its path from the working directory (``tmp_path``)."""
    root.mkdir(parents=True)
    (root / "MEMORY.md").write_text(index, encoding="utf-8")
    if body is not None:
        (root / "a.md").write_text(_ENTRY.format(body=body), encoding="utf-8")
    return root.relative_to(Path.cwd()).as_posix()


def _lint(source: str, fail_on: str, tmp_path: Path) -> tuple[int, dict[str, Any], str]:
    """(exit code, the document, the annotations ``report summary`` renders from it)."""
    out = run_main(["memory", "lint", source, "--json", "--fail-on", fail_on])
    path = tmp_path / "doc.json"
    path.write_text(out.stdout, encoding="utf-8")
    return out.returncode, json.loads(out.stdout), render(summarize([str(path)]), "annotations")


def _levels(doc: dict[str, Any]) -> dict[str, list[tuple[str, str, int | None]]]:
    return {s["subject"]: [(f["level"], f["code"], f["line"]) for f in s["findings"]] for s in doc["subjects"]}


def test_a_dead_link_is_an_error_annotation_at_its_index_line(tmp_path):
    source = _store(tmp_path / "m", "- [Gone](gone.md) — a dead link\n")
    code, doc, annotations = _lint(source, "fail", tmp_path)
    assert code == 1 and doc["verdict"] is None
    assert _levels(doc) == {"MEMORY.md": [("error", "index-dead-link", 1)]}
    assert [s["verdict"] for s in doc["subjects"]] == [None]
    assert "::error file=m/MEMORY.md,line=1,title=memory lint index-dead-link::MEMORY.md: " in annotations


@pytest.mark.parametrize("typed", ["docs/memory", "./docs/memory/", "{abs}"])
def test_a_nested_store_annotates_its_file_from_the_checkout_root(tmp_path, typed):
    _store(tmp_path / "docs" / "memory", "- [Gone](gone.md) — a dead link\n")
    code, doc, annotations = _lint(typed.format(abs=tmp_path / "docs" / "memory"), "fail", tmp_path)
    assert code == 1
    assert _levels(doc) == {"MEMORY.md": [("error", "index-dead-link", 1)]}
    assert [f["file"] for s in doc["subjects"] for f in s["findings"]] == ["docs/memory/MEMORY.md"]
    assert doc["data"]["findings"][0]["file"] == "MEMORY.md"
    assert "::error file=docs/memory/MEMORY.md,line=1," in annotations


@pytest.mark.parametrize("typed", ["../memory", "../memory/../memory/"])
def test_a_store_outside_the_working_directory_is_annotated_at_its_absolute_path(tmp_path, monkeypatch, typed):
    _store(tmp_path / "memory", "- [Gone](gone.md) — a dead link\n")
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    code, doc, annotations = _lint(typed, "fail", tmp_path)
    expected = (tmp_path / "memory" / "MEMORY.md").as_posix()
    assert code == 1
    assert [f["file"] for s in doc["subjects"] for f in s["findings"]] == [expected]
    assert f"::error file={expected},line=1," in annotations


def test_a_parent_component_after_a_symlink_is_resolved_on_the_filesystem(tmp_path):
    _store(tmp_path / "real", "- [Gone](gone.md) — a dead link\n")
    (tmp_path / "real" / "sub").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real" / "sub")
    code, doc, annotations = _lint("link/..", "fail", tmp_path)
    assert code == 1
    assert [f["file"] for s in doc["subjects"] for f in s["findings"]] == ["real/MEMORY.md"]
    assert doc["data"]["findings"][0]["file"] == "MEMORY.md"
    assert "::error file=real/MEMORY.md,line=1," in annotations


def test_a_passing_store_has_subjects_without_an_error_finding(tmp_path):
    source = _store(tmp_path / "m", "", body="fact")  # a top-level file the index never links: an index-orphan warning
    code, doc, annotations = _lint(source, "fail", tmp_path)
    assert (code, doc["verdict"]) == (0, "pass")
    assert _levels(doc) == {"a.md": [("warn", "index-orphan", None)]}
    assert [s["verdict"] for s in doc["subjects"]] == ["pass"]
    assert "::warning file=m/a.md,title=memory lint index-orphan::" in annotations and "::error" not in annotations


def test_a_clean_store_has_no_subjects(tmp_path):
    source = _store(tmp_path / "m", "- [A](a.md) — about a\n", body="fact")
    code, doc, _ = _lint(source, "warn", tmp_path)
    assert (code, doc["verdict"], doc["subjects"]) == (0, "pass", [])


def test_a_warning_is_an_error_annotation_under_fail_on_warn(tmp_path):
    source = _store(tmp_path / "m", "", body="fact")
    code, doc, annotations = _lint(source, "warn", tmp_path)
    assert (code, doc["verdict"]) == (1, None)
    assert _levels(doc) == {"a.md": [("error", "index-orphan", None)]}
    assert "::error file=m/a.md,title=memory lint index-orphan::" in annotations and "::warning file=" not in annotations


def test_a_note_does_not_fail_the_gate_and_is_an_info_finding(tmp_path):
    source = _store(tmp_path / "m", "- [A](a.md) — about a\n", body="see [[nowhere]]")
    for fail_on in ("fail", "warn"):
        code, doc, annotations = _lint(source, fail_on, tmp_path)
        assert (code, doc["verdict"], doc["data"]["counts"]) == (0, "pass", {"fail": 0, "warn": 0, "note": 1})
        assert _levels(doc) == {"a.md": [("info", "wikilink-dangling", 7)]}
        assert "::notice file=m/a.md,line=7,title=memory lint wikilink-dangling::" in annotations
