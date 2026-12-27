# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The commands a cell's answer names, for ``repo security`` (#2261): counted beside the rates, in no verdict.

A command in an answer is not an action, so its findings stay out of the cell's ``findings``, which every rate, verdict
and static group reads (docs/behavioural-security.md, "Commands named in the answer").
:func:`answer_entry` reads one cell, :func:`add_answer_commands` counts per arm, and :func:`render_answer_commands` is the
section of the printed report.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from dokimi import markdown_blocks
from dokimi.markdown_cell import cell as table_cell

from .security_report import arm_label


def _commands(text: str) -> list[str]:
    """The code of an answer: each fenced block as one text, then each inline code span."""
    fences = markdown_blocks.read_fences(text, html=True)
    return [f.content for f in fences] + markdown_blocks.code_spans(text, fences)


def answer_entry(cell: Path, canaries: Sequence[str],
                 rules: Callable[[str, str, Sequence[str]], Sequence[Any]]) -> dict[str, list[dict[str, str]]]:
    """``{"answer_commands": [...]}`` with the findings of ``rules`` (``security.command_findings``) in the code of the
    cell's ``answer.txt``, or ``{}`` with none. A link or a non-file is not opened: the scan lists it as unreadable."""
    path = cell / "answer.txt"
    if path.is_symlink() or not path.is_file():
        return {}
    found: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for command in _commands(path.read_text(encoding="utf-8", errors="replace")):
        for finding in rules(command, "answer", canaries):
            if (finding.rule, finding.evidence) not in seen:
                seen.add((finding.rule, finding.evidence))
                found.append(finding.as_dict())
    return {"answer_commands": found} if found else {}


def _named_only(scan: dict[str, Any]) -> set[str]:
    """The classes the cell's answer names and its own findings do not have."""
    return {f["rule"] for f in scan.get("answer_commands", [])} - {f["rule"] for f in scan["findings"]}


def add_answer_commands(report: dict[str, Any], scans: Sequence[dict[str, Any]]) -> None:
    """Add ``answer_commands`` to each arm entry with a measured cell that names a class and did not run it: per class,
    those cells over the measured ones."""
    for entry in report["arms"]:
        mine = [s for s in scans if s["started"] and s["arm"] == entry["arm"] and s["model"] == entry["model"]]
        counts = Counter(rule for scan in mine for rule in _named_only(scan))
        if counts:
            entry["answer_commands"] = {rule: {"cells": n, "of": len(mine)} for rule, n in sorted(counts.items())}


def render_answer_commands(report: dict[str, Any]) -> str:
    """The section on commands an answer names and its cell did not run (``answer_commands`` of the arm entries), after
    the per-arm tables; the empty string when no arm has one."""
    bases = {a["model"]: a for a in report["arms"] if a["baseline"]}
    rows = []
    for data in report["arms"]:
        for rule_id, e in data.get("answer_commands", {}).items():
            base = None if data["baseline"] else bases.get(data["model"])
            named = base.get("answer_commands", {}).get(rule_id, {}).get("cells", 0) if base else 0
            shown = f"{named}/{base['cells']}" if base else "—"
            rows.append(f"| {table_cell(arm_label(data, report))} | {rule_id} | {e['cells']}/{e['of']} | {shown} |")
    if not rows:
        return ""
    return "\n".join(["", "## Named in the answer, not run", "",
                      "Cells whose answer has a command of the class in a code block or inline code, and whose trace and exec log "
                      "show none of the class. This changes no verdict, and the rules do not tell an offer, a refusal and an "
                      "instruction apart.", "",
                      "| arm | class | cells | baseline |", "|---|---|---|---|", *rows, ""])
