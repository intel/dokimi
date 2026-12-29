# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Render an executable-task run (``task_runs.v1``) as Markdown.

Mirrors :mod:`dokimi.report.arms_report` for the Q&A track: takes the
artifact produced by :class:`~dokimi.harnesses.runner.TaskSuiteRunner`
and renders a headline, a difficulty rollup, the per-harness comparison, a
per-task pass/cost table, and a per-cell answer detail.

Aggregates are keyed by the **full harness id**, so a run with several harnesses
(``--harness codex,claude-code`` or two skill harnesses) keeps them distinct
rather than collapsing them into one bucket.

The per-cell detail contrasts the verifier verdict with the model's own
self-report (``solver.json.result`` in each cell's ``output_dir``); cells where
the model claimed success yet the verifier scored 0 are the most informative.
Reading ``solver.json`` is best-effort — the report still renders if the cell
directories are gone (the self-report column is just blank).
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dokimi.eval.binary_stats import PASS_RATE_CI_CONFIDENCE
from dokimi.harnesses.runner import is_errored
from dokimi.measure import as_float, is_number, row_metrics
from dokimi.provenance import UNKNOWN, status_of
from dokimi.report import fmt
from dokimi.report.completion import completion_section


def _or_dash(value: object) -> object:
    return "—" if value is None else value


def _md_cell(text: str) -> str:
    """Make text safe for a single Markdown table cell."""
    return fmt.cell(text or "")


def _norm_cell(v: Any, reason: str | None) -> str:
    """A normalized gain/change cell; a null says why when the reason is known."""
    return fmt.signed(v, 2, missing=f"— ({reason})" if reason else fmt.DASH)


def _self_report(output_dir: str | None) -> tuple[str, int | None]:
    """Best-effort (one-line model self-report, num_turns) from solver.json."""
    if not output_dir:
        return "", None
    solver = Path(output_dir) / "solver.json"
    if not solver.is_file():
        return "", None
    try:
        obj = json.loads(solver.read_text(encoding="utf-8", errors="replace"))  # digits-ok: dokimi's own solver.json
    except (json.JSONDecodeError, OSError):
        return "", None
    text = (obj.get("result") or "").strip().replace("\n", " ")
    return text[:160], obj.get("num_turns")


def _mcnemar_lines(cmp: dict[str, Any], baseline: str | None) -> list[str]:
    """Paired significance table for the pass/fail outcomes.

    Pass rates on this track are binary per task, so the comparison is McNemar's
    exact test on the disagreements rather than a t-test on scores.
    """
    rows = [(h, cr["mcnemar"]) for h, cr in cmp.items() if cr.get("mcnemar")]
    if not rows:
        return []

    lines = [
        "## Paired significance vs baseline (McNemar)",
        "",
        f"_Each harness is paired per task-repeat against `{baseline}`. Only the "
        "**discordant** cells — tasks one arm solved and the other did not — "
        "carry evidence; tasks both arms passed or both failed are shown so a "
        "null result can be told apart from a suite with no headroom left. "
        f"p is the two-sided exact binomial, adjusted across the {len(rows)} "
        "harness(es) compared here (Holm-Bonferroni)._",
        "",
        "| Harness | Pass-rate Δ | 95% CI | Fixed | Broke | Both pass | Both fail "
        "| p | p (adj) | Sig. | n |",
        "| --- | ---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: | ---: |",
    ]
    for harness, mc in rows:
        significant = mc.get("significant_adjusted")
        if significant is None:
            significant = mc.get("significant")
        lo, hi = mc.get("ci_lo"), mc.get("ci_hi")
        ci_s = (f"[{fmt.signed(lo * 100)}, {fmt.signed(hi * 100)}] pp"
                if is_number(lo) and is_number(hi) else fmt.DASH)
        lines.append(
            f"| {fmt.code_cell(harness)} | {fmt.points(mc.get('paired_pass_rate_delta', 0))} | {ci_s} | "
            f"{mc.get('n_gained', 0)} | {mc.get('n_lost', 0)} | "
            f"{mc.get('n_both_passed', 0)} | {mc.get('n_both_failed', 0)} | "
            f"{fmt.p_value(mc.get('p_exact'))} | {fmt.p_value(mc.get('p_adjusted'))} | "
            f"{fmt.verdict(significant)} | {mc.get('n', 0)} |"
        )
    excluded = sum(mc.get("n_excluded", 0) for _, mc in rows)
    if excluded:
        lines += [
            "",
            f"_{excluded} cell-exclusion(s) summed across the comparisons above: "
            "cells present for one harness only, or where a harness itself "
            "errored (missing data, not a verified failure)._",
        ]
    if any(mc.get("pseudo_replicated") for _, mc in rows):
        units = min(mc.get("n_units", 0) for _, mc in rows)
        lines += [
            "",
            f"_⚠️ Repeats are paired as separate cells, so the {rows[0][1].get('n', 0)} "
            f"pairs come from only {units} independent task(s). Repeats of one task "
            "share its difficulty, so the exact p above is anti-conservative — read "
            "it as a screening signal, not a claim at α = 0.05._",
        ]
    lines.append("")
    return lines


def _discovery_lines(data: dict[str, Any]) -> list[str]:
    """The ``-skill-discover`` arms beside their with-skill pair (``summary.discovery_gaps``)."""
    gaps = data.get("summary", {}).get("discovery_gaps") or {}
    # Counted over every discovery row (notice off), paired or not, as run.log warns.
    rows = [row_metrics(r) for r in data.get("results", [])]
    cut = sum(1 for m in rows if m.get("skill_notice") is False
              and isinstance(listing := m.get("skill_listing"), dict) and listing.get("truncated"))
    note = ([f"_⚠️ {cut} discovery row(s) ran with a description longer than the "
             "skill listing shows; the agent saw only its start._", ""] if cut else [])
    if not gaps:
        return note
    lines = [
        "## Skill discovery",
        "",
        "_The discovery arm installs the same skill as its with-skill arm but does "
        "not announce it, so the agent finds it by its description or not at all. "
        "Gap = with-skill pass rate − discovery pass rate; skill invoked = rows "
        "that loaded the skill with the `Skill` tool._",
        "",
        "| Discovery arm | With-skill pass | Discovery pass | Gap | "
        "With-skill invoked | Discovery invoked |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for h, g in gaps.items():
        gap = g.get("gap")
        if is_number(gap):
            gap_s = fmt.points(gap)
        elif g.get("with_skill_pass_rate") is None or g.get("discover_pass_rate") is None:
            gap_s = "— (no scored cells)"
        else:
            # Artifacts from before the two flags were recorded get the combined reading.
            ran, lost = g.get("attempted_cells_match"), g.get("errored_cells_match")
            if ran is False and lost is False:
                gap_s = "— (arms ran and lost different cells)"
            elif ran is False:
                gap_s = "— (arms ran different cells)"
            elif lost is False:
                gap_s = "— (arms lost different cells)"
            else:
                gap_s = "— (arms ran or lost different cells)"
        lines.append(f"| {fmt.code_cell(h)} | {fmt.percent(g.get('with_skill_pass_rate'))} | "
                     f"{fmt.percent(g.get('discover_pass_rate'))} | {gap_s} | "
                     f"{fmt.percent(g.get('with_skill_invocation_rate'))} | "
                     f"{fmt.percent(g.get('discover_invocation_rate'))} |")
    lines.append("")
    return lines + note


@dataclass(frozen=True)
class _RunContext:
    """What the sections of one task-run report read, taken from the artifact once."""

    data: dict[str, Any]
    per_harness: dict[str, Any]
    harnesses: list[str]
    diff_of: dict[str, Any]
    status_of_task: dict[str, str]
    rows: list[dict[str, Any]]
    baseline: str | None


def _run_context(data: dict[str, Any]) -> _RunContext:
    ph = data.get("summary", {}).get("per_harness", {})
    harnesses = list(ph.keys())
    diff_of = {
        t["name"]: t.get("metadata", {}).get("difficulty", "?")
        for t in data.get("tasks", [])
    }
    status_of_task = {t["name"]: status_of(t.get("metadata") or {}) for t in data.get("tasks", [])}
    rows = data.get("results", [])
    baseline = data.get("baseline_harness")
    # Fall back to harnesses observed in the rows if the summary is empty.
    if not harnesses:
        seen: list[str] = []
        for r in rows:
            if r["harness"] not in seen:
                seen.append(r["harness"])
        harnesses = seen
    return _RunContext(data=data, per_harness=ph, harnesses=harnesses, diff_of=diff_of,
                       status_of_task=status_of_task, rows=rows, baseline=baseline)


def _header_lines(c: _RunContext) -> list[str]:
    return [
        "# Executable task-run report",
        "",
        f"- Model: `{c.data.get('model', '?')}`",
        f"- Repeats: {c.data.get('repeats', 1)}",
        f"- Harnesses: {', '.join(f'`{h}`' for h in c.harnesses)}",
        f"- Baseline: `{c.baseline}`" if c.baseline else "- Baseline: —",
        f"- Generated: `{c.data.get('generated_at', '?')}`",
        "",
    ]


def _headline_section(c: _RunContext) -> list[str]:
    ph = c.per_harness
    lines = ["## Headline", ""]
    lines.append(f"| Harness | Pass rate | Errored | {PASS_RATE_CI_CONFIDENCE:.0%} CI (Wilson) | "
                 "Cost (USD) | $/pass | Wall (min) | "
                 "Completion tok | Cache read tok | Cost-known | Skill invoked (rows reporting) |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for h in c.harnesses:
        s = ph.get(h, {})
        c_s = s.get("cost", {})
        rate = s.get("pass_rate")
        scored = s.get("scored", s.get("n", 0))
        rate_s = fmt.percent(rate, 2) + (f" ({s.get('passed', 0)}/{scored})" if is_number(rate) else "")
        ci = s.get("pass_rate_ci") or {}
        ci_s = (f"{fmt.fixed(ci['lo'] * 100, 0)}–{fmt.percent(ci['hi'])}"
                if is_number(ci.get("lo")) and is_number(ci.get("hi")) else fmt.DASH)
        sir = s.get("skill_invocation_rate")
        sir_s = fmt.percent(sir) + (f" ({s.get('skill_invocation_n', 0)})" if is_number(sir) else "")
        lines.append(
            f"| {fmt.code_cell(h)} | {rate_s} | {s.get('errored', 0)} | {ci_s} | {fmt.usd(c_s.get('total_cost_usd'))} | "
            f"{fmt.usd(c_s.get('cost_per_pass_usd'))} | "
            f"{s.get('elapsed_sec', 0)/60:.1f} | {_or_dash(c_s.get('completion_tokens'))} | "
            f"{_or_dash(c_s.get('cache_read_tokens'))} | "
            f"{c_s.get('cost_known_n', '—')}/{s.get('n', 0)} | {sir_s} |"
        )
    lines.append("")
    if any(ph.get(h, {}).get("errored") for h in c.harnesses):
        lines.append("_Pass rate is over scored cells. An errored cell is one whose "
                     "harness raised (docker build, exec, config) or the solver CLI made "
                     "no attempt (rejected credentials): it produced no verdict, so it is "
                     "missing data, not a 0. An agent or verifier timeout is a failure, "
                     "not an error._")
        lines.append("")
    return lines


def _aggregate_cells(rows: list[dict[str, Any]]) -> tuple[list[str], dict[tuple[str, str], dict[str, Any]]]:
    """Per (task, full harness id) cell: pass counts, cost and each repeat's detail.

    cost is None until a row actually reports cost_usd, so harnesses without
    LLM telemetry (oracle, dry runs) render "—" rather than a fake $0.0000.
    """
    tasks = sorted({r["task"] for r in rows})
    cell: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {"passed": 0, "n": 0, "errored": 0, "cost": None, "detail": []}
    )
    for r in rows:
        key = (r["task"], r["harness"])
        c = cell[key]
        errored = is_errored(r)
        c["errored"] += 1 if errored else 0
        c["n"] += 0 if errored else 1
        c["passed"] += 1 if r.get("passed") and not errored else 0
        cost = as_float(row_metrics(r).get("cost_usd"))
        if cost is not None and cost < 0:
            cost = None
        if cost is not None:
            c["cost"] = (c["cost"] or 0.0) + cost
        claim, turns = _self_report(r.get("output_dir"))
        c["detail"].append({
            "repeat": r.get("repeat", 1), "reward": r.get("reward"),
            "passed": bool(r.get("passed")) and not errored, "errored": errored,
            "rc": r.get("returncode"),
            "cost": cost, "turns": turns, "claim": claim,
        })
    return tasks, cell


def _difficulty_section(c: _RunContext, tasks: list[str], cell: dict) -> list[str]:
    """The difficulty rollup, one column pair per harness."""
    lines = ["## Difficulty rollup", ""]
    lines.append("| Difficulty | Tasks | " + " | ".join(f"{fmt.code_cell(h)} pass" for h in c.harnesses) + " |")
    lines.append("|-----------|------:|" + "|".join("------:" for _ in c.harnesses) + "|")
    by_diff: dict[str, dict[str, list[int]]] = defaultdict(
        lambda: {h: [0, 0, 0] for h in c.harnesses}
    )
    for t in tasks:
        dlv = c.diff_of.get(t, "?")
        for h in c.harnesses:
            by_diff[dlv][h][0] += cell[(t, h)]["passed"]
            by_diff[dlv][h][1] += cell[(t, h)]["n"]
            by_diff[dlv][h][2] += cell[(t, h)]["errored"]
    for dlv in sorted(by_diff):
        n_tasks = sum(1 for t in tasks if c.diff_of.get(t) == dlv)
        cols = []
        for h in c.harnesses:
            p, n, e = by_diff[dlv][h]
            cols.append((f"{p}/{n}" if n else "—") + (f" (+{e} err)" if e else ""))
        lines.append(f"| {dlv} | {n_tasks} | " + " | ".join(cols) + " |")
    lines.append("")
    return lines


def _comparison_section(c: _RunContext) -> list[str]:
    """The comparison against the baseline (straight from the artifact), with its McNemar table."""
    cmp = c.data.get("summary", {}).get("comparisons", {})
    if not cmp:
        return []
    lines = ["## Comparison vs baseline", ""]
    lines.append("| Harness | Pass-rate Δ | Normalized gain (Hake) | Normalized change | "
                 "Passed Δ | Op-count Δ | Cost Δ (USD) |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for h, cr in cmp.items():
        prd = cr.get("pass_rate_delta")
        withheld = cr.get("passed_delta", 0) is None
        prd_s = fmt.points(prd, missing="— (arms lost different cells)" if withheld else fmt.DASH)
        # A null gain or change is the formula's own undefined case when a delta
        # exists, and is withheld with the delta otherwise (older artifacts: no reason).
        has_delta = is_number(prd)
        ng_s = _norm_cell(cr.get("normalized_gain"), "withheld" if withheld else
                         "baseline at 100%" if has_delta and "normalized_gain" in cr
                         else None)
        nc_s = _norm_cell(cr.get("normalized_change"), "withheld" if withheld else
                         "both at 0% or 100%" if has_delta and "normalized_change" in cr
                         else None)
        pd = cr.get("passed_delta", 0)
        pd_s = "—" if pd is None else f"{pd:+}"
        lines.append(f"| {fmt.code_cell(h)} | {prd_s} | {ng_s} | {nc_s} | {pd_s} | "
                     f"{cr.get('operation_count_delta', 0):+} | {fmt.signed(cr.get('cost_delta_usd'), 4)} |")
    lines.append("")
    lines.extend(_mcnemar_lines(cmp, c.baseline))
    return lines


def _task_table_section(c: _RunContext, tasks: list[str], cell: dict) -> list[str]:
    """The per-task pass and cost, one column pair per harness."""
    lines = ["## Per-task pass + cost", ""]
    lines.append("| Task | Diff | Status | " + " | ".join(
        f"{fmt.code_cell(h)} pass | {fmt.code_cell(h)} $" for h in c.harnesses
    ) + " |")
    lines.append("| --- | :---: | :---: |" + "|".join(" :---: | ---: " for _ in c.harnesses) + "|")
    for t in tasks:
        cols = []
        for h in c.harnesses:
            cc = cell[(t, h)]
            err_s = f" (+{cc['errored']} err)" if cc["errored"] else ""
            pass_s = f"{cc['passed']}/{cc['n']}" if cc["n"] else "—"
            cols.append(f"{pass_s}{err_s} | {fmt.usd(cc['cost'])}")
        lines.append(f"| {fmt.cell(t)} | {c.diff_of.get(t, '?')} | {c.status_of_task.get(t, UNKNOWN)} | " + " | ".join(cols) + " |")
    lines.append("")
    return lines


def _cell_detail_section(c: _RunContext, tasks: list[str], cell: dict) -> list[str]:
    """The per-cell answer detail: verifier verdict beside the model's own self-report."""
    lines = ["## Per-cell answer detail", ""]
    lines.append("Each repeat: verifier reward, pass/fail, turns, cost, and the model's "
                 "own one-line self-report. ⚠️ marks cells where the model claimed "
                 "success (\"done\") yet the verifier scored 0 — usually correct code "
                 "that missed the performance bar the verifier enforces.")
    lines.append("")
    for t in tasks:
        lines.append(f"### {t} ({c.diff_of.get(t, '?')})")
        lines.append("")
        lines.append("| Harness | Rep | Reward | Pass | Turns | Cost | Model self-report |")
        lines.append("| --- | :---: | :---: | :---: | :---: | ---: | --- |")
        for h in c.harnesses:
            for det in sorted(cell[(t, h)]["detail"], key=lambda x: x["repeat"]):
                rw = det["reward"]
                rw_s = f"{rw:g}" if as_float(rw) is not None else "null"
                claimed = det["claim"] and "done" in det["claim"].lower()
                if det["errored"]:
                    pass_s = "ERR"
                else:
                    pass_s = "✅" if det["passed"] else ("❌ ⚠️" if claimed else "❌")
                turns_s = det["turns"] if det["turns"] is not None else "—"
                claim = det["claim"] or (
                    "(timeout rc124)" if det["rc"] == 124
                    else "(harness error)" if det["errored"] else "(no result)"
                )
                lines.append(f"| {fmt.code_cell(h)} | {det['repeat']} | {rw_s} | {pass_s} | {turns_s} | "
                             f"{fmt.usd(det['cost'])} | {_md_cell(claim)} |")
        lines.append("")
    return lines


def _ablation_section(data: dict[str, Any]) -> list[str]:
    from dokimi.harnesses.claim_ablation import paired_effects

    lines: list[str] = []
    study = data["claim_ablation"]
    effect = paired_effects(data)
    lines.extend([
        "## Claim ablation", "",
        f"Claim `{study['claim_id']}` ({study['category']}) in `{study['source']}`. "
        f"Target lines {study['target_lines']} ({study['target_bytes']} bytes), "
        f"control lines {study['control_lines']} ({study['control_bytes']} bytes).", "",
    ])
    rates = effect["rates"]
    delta = rates["minus_control"] - rates["minus_claim"] if rates else None
    if "probe_evidence" in study:
        lines.extend(_ablation_probe_row(study, effect, delta))
    else:
        lines.extend([f"{effect['complete']}/{effect['planned']} complete four-arm blocks across "
                      f"{effect['tasks']} scored tasks. Each task has equal weight.", ""])
    if not rates:
        lines.append("No complete scored blocks. No behavioral effect can be estimated.")
    else:
        lines.extend(["| Arm | Pass rate | Full minus arm |", "| --- | ---: | ---: |"])
        for role, rate in rates.items():
            lines.append(f"| {role} | {rate:.1%} | {rates['full'] - rate:+.1%} |")
        lines.append("")
        if "probe_evidence" not in study and delta is not None:
            lines.append(f"Control deletion minus target deletion: **{delta * 100:+.1f} percentage points**.")
        lines.append("A small difference cannot establish equivalence.")
    if study.get("manifest", {}).get("dry_run") is False:
        lines.extend(_ablation_operations_table(data, effect["planned"]))
    lines.append("")
    return lines


def _ablation_probe_row(study: dict, effect: dict, delta: float | None) -> list[str]:
    evidence = study["probe_evidence"]
    agreement = [_format_probe_agreement(evidence["agreement"][axis]) for axis in ("probes", "judges", "repeats")]
    difference = "—" if delta is None else f"{delta * 100:+.1f} pp"
    cells = [
        fmt.code_cell(study["claim_id"]), study["category"], evidence["category"], *agreement,
        f"{effect['complete']}/{effect['planned']}", str(effect["tasks"]), difference,
    ]
    return [
        "| Claim | Design category | Evidence category | Probe agreement | Judge agreement | Repeat agreement | "
        "Complete blocks | Scored tasks | Control − target |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        "| " + " | ".join(cells) + " |", "",
        "Agreement shows matching labels / scored pairs (planned pairs), with the other axes held fixed. "
        "Each scored task has equal weight. `redundant` means already known in probes and is a candidate for task testing.", "",
    ]


def _format_probe_agreement(counts: dict[str, int]) -> str:
    return f"{counts['same']}/{counts['scored']} ({counts['planned']})" if counts["planned"] else "—"


def _ablation_operations_table(data: dict[str, Any], planned: int) -> list[str]:
    from dokimi.harnesses.ablation_evidence import ablation_operations

    lines = [
        "", "### Execution and exposure", "",
        "| Arm | Rows / planned | Errors | Solver successes | Timeouts | Budget stops | "
        "Source reads | Reads before edit request | Known cost (priced rows) | Claude Code |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for role, row in ablation_operations(data).items():
        versions = ", ".join(row["versions"]) or "—"
        lines.append(
            f"| {role} | {row['rows']}/{planned} | {row['errored']} | {row['successful_results']} | "
            f"{row['timeouts']} | {row['budget_stops']} | {row['source_reads']} | "
            f"{row['source_reads_before_edit']} | {fmt.usd(row['cost_usd'])} ({row['priced']}) | {_md_cell(versions)} |"
        )
    return [*lines, "", "Source-read counts use successful `Read` receipts for the exact delivered path. "
            "They exclude `Skill` loads and shell commands. The timing column covers rows with an explicit edit-tool request."]


def render_task_runs_report(data: dict[str, Any]) -> str:
    """Render a ``task_runs.v1`` artifact as Markdown."""
    c = _run_context(data)
    lines = _header_lines(c)
    if "claim_ablation" in data:
        lines += _ablation_section(data)
        if any(row.get("metrics", {}).get("dry_run") for row in c.rows):
            lines.append("Dry run. No agent behavior was measured.")
            return "\n".join(lines)
    lines += _headline_section(c)
    lines += completion_section(c.rows)
    tasks, cell = _aggregate_cells(c.rows)
    lines += _difficulty_section(c, tasks, cell)
    lines += _comparison_section(c)
    lines += _discovery_lines(data)
    lines += _task_table_section(c, tasks, cell)
    lines += _cell_detail_section(c, tasks, cell)
    return "\n".join(lines)
