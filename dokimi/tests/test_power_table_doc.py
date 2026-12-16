# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The power table of docs/benchmarking-and-comparison.md, recomputed from ``stats.paired_test``.

Checks the section "How many questions a verdict needs": its table rows and the
sentence "35.3% at 0.5 points and 27.7% at 1.0". Every expected number is read
from the page; the test only simulates. A change to the method here changes the
numbers, and the page changes in the same PR.
"""

from __future__ import annotations

import random
import re
from pathlib import Path

import pytest

from dokimi.eval import stats

PAGE = Path(__file__).resolve().parents[1] / "docs" / "benchmarking-and-comparison.md"
HEADING = "### How many questions a verdict needs"
DATASETS = 300
SHIFT_COLUMN = {0.5: 3, 1.0: 4}


def _section() -> str:
    text = PAGE.read_text(encoding="utf-8")
    start = text.find(HEADING)
    assert start >= 0, f"{PAGE.name} has no section {HEADING!r}"
    end = text.find("\n### ", start + len(HEADING))
    return text[start : end if end >= 0 else len(text)]


def _page_row(n: int) -> list[float]:
    """The percentages of the table row for ``n`` questions: columns 1 to 4."""
    for line in _section().splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.startswith("|") and cells[0] == str(n):
            assert len(cells) == 5, f"row {n} of the power table has {len(cells)} cells, not 5"
            return [float(c.rstrip("%")) for c in cells[1:]]
    pytest.fail(f"the power table of {PAGE.name} has no row for {n} questions")


def _page_no_verdict_with_difference() -> dict[float, float]:
    """``{0.5: 35.3, 1.0: 27.7}``: the sentence under the table."""
    found = re.search(r"([\d.]+)% at 0\.5 points and ([\d.]+)% at 1\.0", _section())
    assert found, f"{PAGE.name} has no sentence '<x>% at 0.5 points and <y>% at 1.0'"
    return {0.5: float(found.group(1)), 1.0: float(found.group(2))}


def _simulate(n: int, shift: float) -> tuple[float, float]:
    """``(significant %, no-verdict %)`` over the datasets of one cell, to one decimal."""
    kept = rejected = no_verdict = 0
    for s in range(DATASETS):
        rng = random.Random(1000 * n + s + 7)
        treatment: list[float] = []
        control: list[float] = []
        for _ in range(n):
            difficulty = rng.gauss(6.0, 1.5)
            a = difficulty + shift + rng.gauss(0, 1.0)
            b = difficulty + rng.gauss(0, 1.0)
            treatment.append(float(min(10, max(0, round(a)))))
            control.append(float(min(10, max(0, round(b)))))
        result = stats.paired_test(treatment, control, seed=s)
        if result is None or result.get("p") is None:
            continue
        kept += 1
        assert (result["significant"] is True) == (result["p"] < 0.05)
        rejected += result["significant"] is True
        no_verdict += result["significant"] is None
    return round(100 * rejected / kept, 1), round(100 * no_verdict / kept, 1)


@pytest.mark.timeout(300)  # a 30-question cell is ~17 s here: over 60 s under coverage
@pytest.mark.parametrize("shift", [0.0, 0.5, 1.0])
@pytest.mark.parametrize("n", [8, 16, 30])
def test_power_table_cell_matches_the_page(n: int, shift: float) -> None:
    row = _page_row(n)
    sentence = _page_no_verdict_with_difference()
    significant, no_verdict = _simulate(n, shift)
    if shift == 0.0:
        assert (no_verdict, significant) == (row[0], row[1])
    else:
        assert significant == row[SHIFT_COLUMN[shift] - 1]
        if n == 8:
            assert no_verdict == sentence[shift]
