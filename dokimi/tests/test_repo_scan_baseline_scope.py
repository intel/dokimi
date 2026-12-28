# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2224: with ``--baseline``, a baseline failure in a guidance file the head no longer scans is ``no_longer_scanned``, not ``fixed``, and a warning names the file.

Contract: repo-evaluation-contract.md section 8, "A guidance file the baseline scanned" (the paragraph after ``--baseline FILE``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.commands._shared import _baseline_lines
from dokimi.repos.l0.config import apply_baseline
from dokimi.report.summary import render, summarize

MANIFEST = ".github/dokimi/repo.yaml"
HEAD = "schema: repo_manifest.v1\nid: toy\nsource: {url: https://example.invalid/toy}\nguidance:\n"
ALL = HEAD + "  instructions: all\n"
LESS = "the scan covers less than at the baseline: "
TOY = {MANIFEST: ALL + "  also_scan: [docs/dev.md]\n", "AGENTS.md": "# A\n\n- See `docs/dev.md`.\n", "docs/dev.md": "# Dev\n\nRead `docs/gone.md` first.\n"}


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _scan(capsys, root: Path, *argv: str) -> tuple[int, dict]:
    manifest = ["--manifest", MANIFEST] if (root / MANIFEST).exists() else []
    args = build_parser().parse_args(["repo", "scan", str(root), *manifest, *argv, "--json"])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)


def _head(tmp_path: Path, capsys, before: dict[str, str], after: dict[str, str], delete: tuple[str, ...] = ()) -> tuple[int, dict]:
    """The exit code and the report of the head: ``before`` scanned as the baseline, then ``after`` written and ``delete`` removed."""
    root, base = _write(tmp_path / "r", before), tmp_path / "base.json"
    _scan(capsys, root, "--out", str(base))
    _write(root, after)
    for rel in delete:
        (root / rel).unlink()
    code, doc = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    return code, doc["data"]


def _counts(data: dict) -> tuple:
    block = data["baseline"]
    return block["new"], block["known"], block["fixed"], block.get("demoted"), block.get("no_longer_scanned")


def _less(data: dict) -> list[str]:
    return [w for w in data["warnings"] if w.startswith(LESS)]


def test_a_failure_in_an_also_scan_doc_the_manifest_drops_is_no_longer_scanned_and_warned(tmp_path, capsys):
    code, data = _head(tmp_path, capsys, TOY, {MANIFEST: ALL})
    assert (code, *_counts(data)) == (0, 0, 0, 0, 0, 1)
    assert _less(data) == [f"{LESS}docs/dev.md; a baseline failure there counts as no longer scanned, not fixed"]


NARROWED = {
    "instructions": ({MANIFEST: ALL, "AGENTS.md": "# A\n", "CLAUDE.md": "Read `docs/gone.md`.\n", "docs/a.md": ""},
                     {MANIFEST: HEAD + "  globs: ['**/AGENTS.md']\n"}, "CLAUDE.md"),
    "globs": ({MANIFEST: HEAD + "  globs: ['**/AGENTS.md']\n", "AGENTS.md": "# A\n", "docs/AGENTS.md": "Read `docs/gone.md`.\n"},
              {MANIFEST: HEAD + "  globs: ['AGENTS.md']\n"}, "docs/AGENTS.md"),
    "import": ({"CLAUDE.md": "@docs/dev.md\n", "docs/dev.md": "Read `docs/gone.md`.\n"}, {"CLAUDE.md": "# C\n"}, "docs/dev.md"),
}


@pytest.mark.parametrize("case", list(NARROWED))
def test_a_file_the_guidance_no_longer_selects_is_no_longer_scanned(tmp_path, capsys, case):
    before, after, dropped = NARROWED[case]
    code, data = _head(tmp_path, capsys, before, after)
    assert (code, *_counts(data)) == (0, 0, 0, 0, 0, 1)
    assert [w.partition(";")[0] for w in _less(data)] == [LESS + dropped]


def test_the_failures_of_a_deleted_guidance_file_stay_fixed(tmp_path, capsys):
    code, data = _head(tmp_path, capsys, TOY, {MANIFEST: ALL, "AGENTS.md": "# A\n"}, delete=("docs/dev.md",))
    assert (code, *_counts(data)) == (0, 0, 0, 1, 0, 0) and not _less(data)


def test_each_failure_of_the_file_counts_and_one_really_fixed_beside_it_stays_fixed(tmp_path, capsys):
    twice = "Read `docs/gone.md` and `docs/lost.md`, then `docs/gone.md`.\n"
    code, data = _head(tmp_path, capsys, {**TOY, "docs/dev.md": twice, "AGENTS.md": "Read `docs/new.md`.\n"}, {MANIFEST: ALL, "docs/new.md": "# N\n"})
    assert (code, *_counts(data)) == (0, 0, 0, 1, 0, 3)


def test_a_file_with_no_failure_is_named_too_and_the_others_with_it(tmp_path, capsys):
    before = {**TOY, MANIFEST: ALL + "  also_scan: [docs/dev.md, docs/fine.md]\n", "docs/fine.md": "# Fine\n"}
    data = _head(tmp_path, capsys, before, {MANIFEST: ALL})[1]
    assert [w.partition(";")[0] for w in _less(data)] == [f"{LESS}docs/dev.md, docs/fine.md"]


def test_the_count_reaches_the_annotations_of_report_summary(tmp_path, capsys):
    root, base = _write(tmp_path / "r", TOY), tmp_path / "base.json"
    _scan(capsys, root, "--out", str(base))
    _write(root, {MANIFEST: ALL})
    out = tmp_path / "repo-scan.json"
    out.write_text(json.dumps(_scan(capsys, root, "--baseline", str(base))[1]), encoding="utf-8")
    lines = render(summarize([str(out)]), "annotations").splitlines()
    assert lines[0].endswith("; baseline: 0 new fail, 0 known, 0 fixed, 1 no longer scanned")
    assert any(line.startswith("::warning") and f"{LESS}docs/dev.md" in line for line in lines)


def _claim(file: str, status: str, **extra) -> dict:
    return {"file": file, "line": 1, "kind": "path", "claim": "gen/x.h", "status": status, "why": "w", "source": "framework", **extra}


CONFIG = {"source": None, "identifiers": "unresolved", "gitignored": "unresolved", "generated": "unresolved", "dependencies": "unresolved", "ignore": []}


@pytest.mark.parametrize("config", [True, False], ids=["scan_config", "no-scan_config"])
def test_every_baseline_failure_not_failed_now_has_one_count(config):
    old = {"files": ["A.md", "B.md", "C.md", "D.md"], "claims": [_claim(f, "fail") for f in ("A.md", "A.md", "B.md", "C.md", "D.md")]}
    held = _claim("C.md", "unresolved_ignored")  # a repository's own claim in a file the scan dropped, held by an entry the baseline lacked
    head = {"files": ["A.md"], "claims": [_claim("A.md", "fail"), _claim("A.md", "ok"), held]}
    if config:
        old["scan_config"], head["scan_config"] = CONFIG, {**CONFIG, "ignore": [{"pattern": "gen/*", "kind": None}]}
    block = apply_baseline(head, old, "b.json", files=["A.md", "B.md", "C.md"])
    demoted = block.get("demoted", 0)
    assert block["fixed"] + demoted + block.get("no_longer_scanned", 0) == 4
    assert (block["known"], block["fixed"], demoted, block.get("no_longer_scanned")) == ((1, 2, 1, 1) if config else (1, 3, 0, 1))


@pytest.mark.parametrize("entry", ["B.md", {"path": "B.md"}, {"path": "B.md", "tokens": 3}], ids=["string", "object", "object-with-more"])
def test_an_entry_of_files_is_a_path_or_an_object_with_one(entry):
    old = {"files": [entry, 7, {"path": None}], "claims": [_claim("B.md", "fail")]}
    assert apply_baseline({"files": [], "claims": []}, old, "b.json", files=["B.md"]).get("no_longer_scanned") == 1
    assert apply_baseline({"files": [entry], "claims": []}, old, "b.json", files=["B.md"]).get("no_longer_scanned") == 0


@pytest.mark.parametrize(("old_files", "files"), [(None, ["B.md"]), ("B.md", ["B.md"]), ({"B.md": 1}, ["B.md"]), (["B.md"], None)],
                         ids=["absent", "a-string", "an-object", "no-tree"])
def test_a_baseline_with_no_list_of_files_and_a_head_with_no_tree_compare_nothing(old_files, files):
    old = {"claims": [_claim("B.md", "fail")], **({} if old_files is None else {"files": old_files})}
    head: dict = {"files": [], "claims": []}
    block = apply_baseline(head, old, "b.json", files=files)
    assert (block["fixed"], "no_longer_scanned" in block, "warnings" in head) == (1, False, False)


def test_the_console_line_adds_the_count_after_demoted_only_above_zero():
    block = {"source": "b.json", "known": 0, "new": 0, "fixed": 2, "demoted": 1}
    assert _baseline_lines({**block, "no_longer_scanned": 3}) == ["  baseline b.json: 0 new fail, 0 known, 2 fixed, 1 demoted, 3 no longer scanned"]
    assert _baseline_lines({**block, "no_longer_scanned": 0}) == ["  baseline b.json: 0 new fail, 0 known, 2 fixed, 1 demoted"]
