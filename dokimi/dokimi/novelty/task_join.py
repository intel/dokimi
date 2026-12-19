# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Join a novelty diagnosis to the task-level effect of the same edit (AC-J02-004, docs/user-journeys/journeys.md).

Only the task effect decides ``improved_in_task_outcomes``; the novelty numbers sit beside it.
"""

from __future__ import annotations

from typing import Any

from dokimi.files import InputError
from dokimi.markdown_cell import cell as md_cell

_REASONS = {
    "regressed": "the edit made task outcomes worse",
    "no_change": "the 95% interval of the task effect includes 0",
    "inconclusive": "too few paired tasks or sessions were scored to read an effect",
}


def select_pair(agent_run: dict[str, Any], pair: tuple[str, str] | None) -> tuple[str, str]:
    """The ``(treated, reference)`` pair to join: the one given, or the run's only one."""
    pairs = sorted({(row["treated"], row["reference"]) for row in agent_run.get("variants", [])})
    if not pairs:
        raise InputError("the agent run has no variants: rerun `agent run` with --compare EDITED=ORIGINAL "
                         "(docs/coding-harnesses.md, \"Compare an edited skill with its original\")")
    if pair is None:
        if len(pairs) > 1:
            raise InputError("the agent run compares more than one pair; choose one with --compare: "
                             + ", ".join(f"{a}={b}" for a, b in pairs))
        return pairs[0]
    if pair not in pairs:
        raise InputError(f"the agent run has no --compare {pair[0]}={pair[1]}; it has "
                         + ", ".join(f"{a}={b}" for a, b in pairs))
    return pair


def join(novelty: dict[str, Any], agent_run: dict[str, Any], pair: tuple[str, str] | None = None, *,
         reference_novelty: dict[str, Any] | None = None, scoring: str = "lenient") -> dict[str, Any]:
    """The joined report. ``improved_in_task_outcomes`` is true only when every agent route improved."""
    treated, reference = select_pair(agent_run, pair)
    routes = [row for row in agent_run["variants"] if (row["treated"], row["reference"]) == (treated, reference)]
    overall = _overall({row["outcome"] for row in routes})
    return {
        "scoring": scoring,
        "novelty": _novelty(novelty, scoring),
        "reference_novelty": _novelty(reference_novelty, scoring) if reference_novelty is not None else None,
        "task": {"agent_run": agent_run.get("run_id"), "treated": treated, "reference": reference,
                 "routes": [{k: v for k, v in row.items() if k not in ("treated", "reference")} for row in routes]},
        "task_outcome": overall,
        "improved_in_task_outcomes": overall == "improved",
        "conclusion": _conclusion(overall, treated, reference),
    }


def _overall(outcomes: set[str]) -> str:
    """Improved only when every route improved; a regression on any route outweighs an unread one."""
    if outcomes == {"improved"}:
        return "improved"
    for outcome in ("regressed", "inconclusive"):
        if outcome in outcomes:
            return outcome
    return "no_change"


def _novelty(artifact: dict[str, Any], scoring: str) -> dict[str, Any]:
    row = (artifact.get("paired") or {}).get(scoring)
    if not isinstance(row, dict):  # novelty.v1 does not require `paired`: an atoms-only file has none
        raise InputError(f"the novelty file of {artifact['artifact']['ref']} has no paired {scoring} result: "
                         "pass the novelty.json of `content novelty analyze` or `probe`")
    return {"ref": artifact["artifact"]["ref"], "ref_digest": artifact["artifact"].get("ref_digest"),
            "model": artifact["model"], "judge_model": artifact["judge_model"], "run_id": artifact.get("run_id"),
            "added": row["added"], "ci95_added": row.get("ci95_added"), "n_paired": row["n_paired"]}


def _conclusion(outcome: str, treated: str, reference: str) -> str:
    if outcome == "improved":
        return (f"Task outcomes improved: {treated} scored above {reference} on every agent route, "
                "each 95% interval above 0.")
    return (f"No improvement in task outcomes is shown for {treated} over {reference}: {_REASONS[outcome]}. "
            "Novelty measures what the skill adds to the model's answers, not a task effect.")


def render_markdown(report: dict[str, Any]) -> str:
    """The joined report for people: the conclusion first, then the task effect, then the novelty diagnosis."""
    task = report["task"]
    lines = [f"# {task['treated']} vs {task['reference']}: novelty and task effect", "",
             f"**{report['conclusion']}**", "",
             "## Task effect (decides the conclusion)", "",
             "Rubric credit is checker points / 100; the effect is treated minus reference, averaged over tasks.", "",
             "| Agent | Model | Effect | 95% CI | Paired tasks | Paired sessions | Outcome |",
             "|---|---|---|---|---|---|---|"]
    for row in task["routes"]:
        effect = "n/a" if row["effect"] is None else f"{row['effect']:+.3f}"
        ci = "n/a" if row["ci95"] is None else f"[{row['ci95'][0]:+.3f}, {row['ci95'][1]:+.3f}]"
        lines.append(f"| {md_cell(row['agent'])} | {md_cell(row['model'])} | {effect} | {ci} | {row['paired_tasks']} | "
                     f"{row['paired_sessions']} of {row['planned_sessions']} | {row['outcome']} |")
    lines += ["", f"## Novelty diagnosis ({report['scoring']} scoring, not a task effect)", "",
              "| Skill | Model | Added | 95% CI | Paired atoms |", "|---|---|---|---|---|"]
    for name, row in (("reference", report["reference_novelty"]), ("treated", report["novelty"])):
        if row is None:
            continue
        ci = "n/a" if row["ci95_added"] is None else f"[{row['ci95_added'][0]:.3f}, {row['ci95_added'][1]:.3f}]"
        lines.append(f"| {name}: {md_cell(row['ref'])} | {md_cell(row['model'])} | {row['added']:.3f} | {ci} | "
                     f"{row['n_paired']} |")
    return "\n".join(lines) + "\n"
