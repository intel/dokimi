# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Spend controls of the paid CLI leaves (issue #940, VISION.md: spend "should be configurable").

``scripts/cli_spend_controls.py`` joins the parser tree to ``cli_routes.cost_of``. A paid
leaf without a dollar cap flag must be written out in ``UNCAPPED`` below, so a new paid
command cannot ship without one unnoticed. Remove a path from the list when its leaf gets
a ``--max-usd``; the test fails on a stale row too.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "cli_spend_controls", PROJECT / "scripts" / "cli_spend_controls.py"
)
assert _spec and _spec.loader
scs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scs)

# Paid leaves with no cap flag yet: the cost is not metered per invocation.
# Delivery scan records each call. Skill proposal searches use --max-evals as a stopping
# threshold and --max-proposals to limit attempts. Holdout evaluation adds answer and judge calls.
UNCAPPED = frozenset(
    """
agent run
answers generate
arms matrix-run
arms run
benchmark batch
benchmark run
catalog trigger-probe
delivery scan
eval judge agreement
eval questions generate
eval questions refine
eval redteam
eval score checklist
eval score pairwise
eval score panel
eval score ragas
eval score reference
evaluate
explore run
repo reach
repo skill-reach
scan choice
skill propose
subjects run
tasks run
""".split("\n")
) - {""}


def test_the_uncapped_paid_commands_are_exactly_the_ones_written_out_here():
    """Issue #940: a paid leaf without a cap flag must be listed (VISION.md: spend should be configurable)."""
    found = {r["path"] for r in scs.paid_leaves() if not r["capped"]}
    assert sorted(found - UNCAPPED) == [], "paid leaf without a cap flag, add one or list it"
    assert sorted(UNCAPPED - found) == [], "listed leaf now has a cap flag or is not paid"


def test_summary_counts_capped_uncapped_and_no_control():
    """Issue #940: `summary` counts capped, uncapped and no-control leaves."""
    rows = [
        {"path": "a", "capped": True, "preview": False},
        {"path": "b", "capped": False, "preview": True},
        {"path": "c", "capped": False, "preview": False},
    ]
    assert scs.summary(rows) == {"paid": 3, "capped": 1, "uncapped": 2, "no_control": 1}


def test_summary_of_no_paid_leaf_is_all_zero():
    """Issue #940: no paid leaf gives all-zero counts."""
    assert scs.summary([]) == {"paid": 0, "capped": 0, "uncapped": 0, "no_control": 0}


def test_json_output_ends_with_the_summary_line(capsys):
    """Issue #940: `--json` prints one row per leaf, then the summary line."""
    assert scs.main(["--json"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert json.loads(lines[-1]) == scs.summary(scs.paid_leaves())
    assert [json.loads(x) for x in lines[:-1]] == scs.paid_leaves()


def _walk(parser, path=()):
    """Leaves of the parser tree, walked here on its own so a bug in `scs._leaves` shows."""
    subs = [a for a in parser._actions if type(a).__name__ == "_SubParsersAction"]
    if not subs:
        yield path, {o for a in parser._actions for o in a.option_strings}
    for action in subs:
        for name in action.choices:
            yield from _walk(action.choices[name], (*path, name))


def test_the_inventory_counts_every_paid_leaf_of_the_parser_tree():
    """Issue #940: the rows are the paid leaves of the parser tree, walked here independently."""
    paid = {
        " ".join(path): "--max-usd" in flags
        for path, flags in _walk(scs.cli.build_parser())
        if scs.cli_routes.cost_of(path) == scs.cli_routes.PAID
    }
    rows = scs.paid_leaves()
    assert {r["path"]: r["capped"] for r in rows} == paid
    assert len(rows) == len(paid)
    counts = scs.summary(rows)
    assert counts["paid"] == len(paid) == counts["capped"] + counts["uncapped"]
    assert counts["uncapped"] == len(UNCAPPED)


def test_cap_and_preview_are_read_from_the_flags_of_a_real_command():
    """Issue #940: cap and preview come from the flags a real command takes."""
    rows = {r["path"]: r for r in scs.paid_leaves()}
    assert rows["evaluate"] == {"path": "evaluate", "capped": False, "preview": False}
    assert rows["tasks run"]["preview"] is True and rows["tasks run"]["capped"] is False
    assert rows["tools preference"] == {"path": "tools preference", "capped": True, "preview": True}
    assert rows["repo run"] == {"path": "repo run", "capped": True, "preview": False}


def test_every_cap_flag_is_taken_by_some_leaf_of_the_parser_tree():
    """Issue #940: a cap flag no leaf takes any more (a renamed `--budget`) is dropped from `CAP_FLAGS`."""
    taken = set().union(*(flags for _, flags in scs._leaves(scs.cli.build_parser())))
    assert sorted(scs.CAP_FLAGS - taken) == []


def test_a_dry_run_that_still_calls_the_model_is_not_listed_as_a_preview():
    """Issue #940: `eval questions refine --dry-run` only skips the output file, so it is no spend preview."""
    rows = {r["path"]: r for r in scs.paid_leaves()}
    assert rows["eval questions refine"] == {
        "path": "eval questions refine",
        "capped": False,
        "preview": False,
    }


def test_subjects_run_work_dry_run_is_not_listed_as_a_preview():
    """Issue #940: `subjects run --work-dry-run` still runs the awareness matrix, so it is no spend preview."""
    rows = {r["path"]: r for r in scs.paid_leaves()}
    assert rows["subjects run"] == {"path": "subjects run", "capped": False, "preview": False}
    assert "--work-dry-run" not in scs.PREVIEW_FLAGS
