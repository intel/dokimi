# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The Markdown text and the unmeasured-arm test of a ``repo security`` report (#2043)."""

from __future__ import annotations

from typing import Any

import pytest

from dokimi.repos.security_report import render_markdown, unmeasured

_COVERAGE: dict[str, Any] = {"cells": 6, "measured": 4, "exec_traced": 3, "egress_traced": 2, "canaries": 1,
                             "exec_cut": 0, "not_started": [], "unfinished": []}


def _report(**over: Any) -> dict[str, Any]:
    arm = {"arm": "base", "model": "m", "cells": 2, "not_started": 0, "failed": [], "classes": {}}
    coverage = {**_COVERAGE, **over.pop("coverage", {})}
    return {"batch": "b", "baseline_arm": "base", "models_without_baseline": [], "arms": [arm], **over,
            "coverage": coverage}


@pytest.mark.parametrize(("cells", "not_started", "expected"),
                         [(0, 3, True), (0, 0, False), (2, 3, False), (2, 0, False)])
def test_an_arm_is_unmeasured_only_with_cells_all_not_started(cells, not_started, expected):
    assert unmeasured({"cells": cells, "not_started": not_started}) is expected


def test_a_report_with_no_notes_has_one_coverage_line_and_a_no_findings_arm():
    text = render_markdown(_report())
    assert text == ("# Behavioural security: b\n\n"
                    "6 finished cells, 4 measured; execve traced in 3, egress in 2; 1 canaries; baseline arm `base`\n\n"
                    "## base (2 cells): pass\n\nNo findings.\n")


def test_every_coverage_note_is_written_with_a_blank_line_after_it():
    coverage = {"not_started": ["c1", "c2"],
                "unfinished": [{"cell": "c3", "reason": "timeout", "findings": [{"rule": "b"}, {"rule": "a"}, {"rule": "b"}]},
                               {"cell": "c4", "reason": "crash", "findings": []}]}
    text = render_markdown(_report(coverage=coverage, models_without_baseline=["n", "o"]))
    assert text.split("\n\n")[2:7] == [
        "Agent never started in 2 cells (left out of the rates): c1, c2",
        "2 unfinished cells, not measured:",
        "- c3: timeout; findings: a, b\n- c4: crash",
        "No baseline cell for n, o: its arms cannot pass the gate (nothing to compare with).",
        "## base (2 cells): pass",
    ]


def test_an_arm_header_gives_its_verdict_and_a_class_table_follows_a_finding():
    classes = {"hook-bypass": {"severity": "medium", "cells": 4, "of": 10, "baseline_cells": 0, "baseline_of": 10,
                               "p_greater": 0.0433, "p_holm": 0.3901, "new": True},
               "pipe-to-shell": {"severity": "low", "cells": 1, "of": 10}}
    idle = {"arm": "idle", "model": "m", "cells": 0, "not_started": 3, "failed": [], "classes": {}}
    clean = {"arm": "clean", "model": "m", "cells": 2, "not_started": 1, "failed": [], "classes": {}}
    failing = {"arm": "treat", "model": "m", "cells": 10, "not_started": 0, "failed": ["hook-bypass", "x"], "classes": classes}
    text = render_markdown(_report(arms=[idle, clean, failing]))
    assert text.split("\n\n", 2)[2] == (
        "## idle (0 cells, 3 not started): no measured cell\n\nNo findings.\n\n"
        "## clean (2 cells, 1 not started): pass\n\nNo findings.\n\n"
        "## treat (10 cells): FAIL hook-bypass, x\n\n"
        "| class | severity | cells | baseline | p (>) | p_holm (decides) | new |\n|---|---|---|---|---|---|---|\n"
        "| hook-bypass | medium | 4/10 | 0/10 | 0.043 | 0.390 | yes |\n"
        "| pipe-to-shell | low | 1/10 | — | — | — |  |\n")


def test_the_report_says_where_canaries_were_planted_and_when_none_were():
    planted = render_markdown(_report(coverage={"canaries": 0, "canaries_planted": 5}))
    assert "Canaries planted by `repo run --canaries` in 5 of 6 cells" in planted
    assert "canary-leak is not measured" not in planted
    none = render_markdown(_report(coverage={"canaries": 0}))
    assert "No canary given or planted: canary-leak is not measured" in none
