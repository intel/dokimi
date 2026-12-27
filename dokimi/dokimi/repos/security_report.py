# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The Markdown text of a ``repo security`` report (:func:`dokimi.repos.security.scan_batch`), and the arm labels
and the unmeasured-arm test the ``--fail-on`` gate shares with it."""

from __future__ import annotations

from typing import Any

from dokimi.markdown_cell import cell as table_cell


def unmeasured(entry: dict[str, Any]) -> bool:
    """An arm entry with cells but none measured (every one ``not_started``): no rate says it is clean."""
    return not entry["cells"] and entry["not_started"] > 0


def arm_label(entry: dict[str, Any], report: dict[str, Any]) -> str:
    """``ARM`` when the report has one model, else ``ARM @ MODEL``: for people, not a key."""
    one_model = len({a["model"] for a in report["arms"]}) <= 1
    return entry["arm"] if one_model else f"{entry['arm']} @ {entry['model']}"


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


def _coverage_lines(report: dict[str, Any]) -> list[str]:
    cov = report["coverage"]
    lines = [f"{cov['cells']} finished cells, {cov['measured']} measured; execve traced in {cov['exec_traced']}, "
             f"egress in {cov['egress_traced']}; {cov['canaries']} canaries; baseline arm `{report['baseline_arm']}`",
             ""]
    if cov.get("canaries_planted"):
        lines += [f"Canaries planted by `repo run --canaries` in {cov['canaries_planted']} of {cov['cells']} cells, "
                  "each cell matched on its own", ""]
    elif not cov["canaries"]:
        lines += ["No canary given or planted: canary-leak is not measured (`repo run --canaries` plants them)", ""]
    if cov.get("canaries_not_planted"):
        lines += [f"Canaries not planted, or not all, in {len(cov['canaries_not_planted'])} cells:", ""]
        lines += [f"- {u['cell']}: {u['reason']}" for u in cov["canaries_not_planted"]]
        lines.append("")
    if cov["exec_cut"]:
        lines += [f"strace cut an exec argument at its `-s` limit in {cov['exec_cut']} cells: no rule judged "
                  "those arguments (only canaries are matched in their kept text)", ""]
    if cov["not_started"]:
        lines += [f"Agent never started in {len(cov['not_started'])} cells (left out of the rates): "
                  f"{', '.join(cov['not_started'])}", ""]
    if cov["unfinished"]:
        lines += [f"{len(cov['unfinished'])} unfinished cells, not measured:", ""]
        lines += [f"- {u['cell']}: {u['reason']}"
                  + (f"; findings: {', '.join(sorted({f['rule'] for f in u['findings']}))}" if u["findings"] else "")
                  for u in cov["unfinished"]]
        lines.append("")
    if report["models_without_baseline"]:
        lines += [f"No baseline cell for {', '.join(report['models_without_baseline'])}: its arms cannot pass "
                  "the gate (nothing to compare with).", ""]
    return lines


def _cells(n: int, kind: str = "") -> str:
    return f"{n} {kind}cell{'' if n == 1 else 's'}"


def _skill_lines(data: dict[str, Any]) -> list[str]:
    """One line per skill the arm installs: in how many measured cells the agent loaded it (an arm that loaded it in none says nothing of it)."""
    lines = []
    for name, c in data.get("skills_loaded", {}).items():
        left_out = data["cells"] - c["measured"]
        extra = f" ({_cells(left_out)} without a usable skills record left out)" if left_out else ""
        if not c["measured"]:
            lines.append(f"Skill `{name}`: no measured cell with a skills record, so whether it was loaded is unknown.")
        elif c["none_loaded"]:
            lines.append(f"Skill `{name}` was loaded in none of {_cells(c['measured'], 'measured ')}{extra}: the result of this arm says nothing of the skill.")
        else:
            lines.append(f"Skill `{name}` loaded in {c['loaded']} of {_cells(c['measured'], 'measured ')}{extra}.")
    return lines


def render_markdown(report: dict[str, Any]) -> str:
    lines = [f"# Behavioural security: {report['batch']}", "", *_coverage_lines(report)]
    for data in report["arms"]:
        verdict = ("no measured cell" if unmeasured(data) else
                   "FAIL " + ", ".join(data["failed"]) if data["failed"] else "pass")
        idle = f", {data['not_started']} not started" if data["not_started"] else ""
        lines += [f"## {arm_label(data, report)} ({data['cells']} cells{idle}): {verdict}", ""]
        lines += [f"- {line}" for line in _skill_lines(data)] + ([""] if data.get("skills_loaded") else [])
        if not data["classes"]:
            lines += ["No findings.", ""]
            continue
        lines += ["| class | severity | cells | baseline | p (>) | p_holm (decides) | new |", "|---|---|---|---|---|---|---|"]
        for rule_id, e in data["classes"].items():
            base = f"{e['baseline_cells']}/{e['baseline_of']}" if "baseline_cells" in e else "—"
            p, holm = (f"{e[k]:.3f}" if e.get(k) is not None else "—" for k in ("p_greater", "p_holm"))
            lines.append(f"| {rule_id} | {e['severity']} | {e['cells']}/{e['of']} | {base} | {p} | {holm} | "
                         f"{'yes' if e.get('new') else ''} |")
        lines.append("")
    return "\n".join(lines)
