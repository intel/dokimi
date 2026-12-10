# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Read documented November pilot checks whose underlying outputs are prose."""

from __future__ import annotations

import re
from pathlib import Path


def published_checks(archive: Path, profile: str) -> tuple[dict[int, tuple[str, str, str]], tuple[str, ...]]:
    if profile == "sklearnex":
        return _sklearnex(archive / "pilot-sklearnex-dokimi-2026-11.md")
    return _toolkit(archive / "cards-toolkit-manager-2026-11.md")


def _sklearnex(path: Path) -> tuple[dict[int, tuple[str, str, str]], tuple[str, ...]]:
    text = path.read_text(encoding="utf-8-sig")
    release = re.search(r"^\| sklearnex [\d.]+ \| [^|]+ \| \*\*(FAIL)\*\* \| (.+?) \|$", text, re.MULTILINE)
    coverage = re.search(r"sklearnex \*\*(\d+)%\*\* weighted", text)
    rows: dict[int, tuple[str, str, str]] = {}
    if release:
        rows[1] = (release[1], release[2], str(path))
    if coverage and "28/28 behave as intended" in text:
        score = int(coverage[1])
        rows[5] = ("PASS" if score >= 70 else "FAIL", f"{score}% weighted pilot coverage and both controls reported; source mix unavailable", str(path))
    rows[7] = ("OPEN", "Pilot compared a combined docs arm. Shipping helper effects lack v1.5 evidence.", str(path))
    return rows, (
        "The badge preserves the pilot’s weighted checker-success Usage. Action 6 also shows the v1.5 point score where coverage permits.",
        "The saved Round 2 Usage export has checker verdicts and total points. Raw sklearnex transcripts were unavailable. Choice uses the published training-only counts.",
        "Codex has two saved repeats per task. Available repeats reproduce the pilot score and cannot establish pass on all three repeats.",
    )


def _toolkit(path: Path) -> tuple[dict[int, tuple[str, str, str]], tuple[str, ...]]:
    text = path.read_text(encoding="utf-8-sig")
    rows: dict[int, tuple[str, str, str]] = {}
    for action, label in {1: "L1 install as pasted", 2: "L1 retire loudly", 5: "L2 coverage"}.items():
        match = re.search(r"^\| " + re.escape(label) + r"[^|]*\| \*\*FAIL\.\*\* (.+?) \|$", text, re.MULTILINE)
        if match:
            rows[action] = ("FAIL", match[1], str(path))
    listing = re.search(r"^\| L1 listings point home \| \*\*Partial\.\*\* (.+?) \|$", text, re.MULTILINE)
    if listing:
        rows[3] = ("OPEN", listing[1], str(path))
        if "no llms.txt" in listing[1]:
            rows[4] = ("FAIL", "The pilot found no llms.txt at the published docs site", str(path))
    if "The repo ships no AGENTS.md, skill or MCP" in text:
        rows[7] = ("FAIL", "No shipping helper recorded", str(path))
    return rows, (
        "The badge preserves historical checker-success Usage. The pilot scored 6 of 17 planned tasks and did not record the full v1.5 rubric.",
        "The replay excludes the smoke session and treats the 11 unavailable tasks as inconclusive. The exact v1.5 score is unavailable.",
        "Choice uses archived training-only answers and the historical regex rules. Web search was not run.",
    )
