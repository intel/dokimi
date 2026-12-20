# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``repo report``: one row per (task, arm, model) over the cells of a batch directory.

- **success**: cells whose grade passed the task's gate, over every finished
  cell. A grader failure counts as a failure (contract §4.2) and is also
  counted on its own. Score-only tasks report the mean of ``score.metric``
  instead, a grader failure counting as 0.
- **missing**: cells planned or started that have no ``result.json``. They
  never finished, so they are left out of the rate rather than counted as
  failures; rerun the batch to fill them.
- **unsupported**: cells not run because the host did not meet their task's
  ``host`` requirements (``unsupported.json``, with the reason). They are
  neither failures nor missing.
- **probe failed**: cells not run because the host probe failed for a task with
  ``host`` requirements (``probe_failed.json``): no verdict on the host, so
  not unsupported, and not missing either; rerun on a host whose probe works.
- cost, turns and tokens (``input_tokens``, ``output_tokens``,
  ``cache_read_tokens``, ``cache_write_tokens``) are means over
  finished cells, as the harness reported them.
- **uptake**: for an arm that added a file or an MCP server, the cells whose
  agent used it (``result.json`` ``uptake``, see :mod:`.uptake`) over the
  cells with a trace to count from.
- **first useful**: for a task that declares a ``useful`` definition, the cells that observed the first useful
  result (``result.json`` ``first_useful``, see :mod:`.useful`): how many, their median seconds and steps, and why the
  others did not (``never``, ``unobserved``, ``untimed``, ``timeout``). Cells that name both kinds get one such line
  per kind.
- skill arms add ``skill_invoked`` (cells whose agent used the expected skill,
  or any installed one when the task names none) and, when the task has an
  ``expected_skill``, ``skill_selected_correct`` (cells that used it first; ``skill_expected``
  counts the cells that have one).
  Cells whose trace could not be read, or holds no event and no result (the
  harness did not start), are left out of both (``skill_measured`` counts the rest).

A warning is printed when the trace says a model other than the requested one
answered a cell (``model_resolved``): a harness alias can pin an older model.

A row's ``process`` holds the mean ``result.json`` ``process`` counts of its
cells (:mod:`.process_counts`), printed on a line of its own under the row.

A row's ``parse_errors`` counts its cells whose ``grade.json`` has
``metrics.parse_error`` true: the grader ran, and the agent's answer held no
findings JSON that parsed, so the run counts as failed (contract §4.5). A
cell whose ``result.json`` says ``grader_failure`` is counted there, not
here. The table notes it only when it is not 0: ``scored 0`` on a score row,
``counted as failed`` on a gate row.

``--hits`` (:func:`load_hits`) lists instead each credited (thread, finding)
pair of the ``dokimi:review_replay`` cells, from ``grade.json``
``details.matches``.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from dokimi.digest_entries import children_holding, unlistable_message
from dokimi.eval.binary_stats import wilson_interval
from dokimi.eval.sign_flip import round_off_zero
from dokimi.measure import as_float, is_number
from dokimi.repos.egress import PROXIED_NETWORK
from dokimi.provenance import STATUSES, UNKNOWN
from dokimi.model_names import same_model

from .batch_ledger import recorded_execution
from .grading import SCORE_BOUND, read_grade_json
from .host import fingerprint_id
from .process_counts import process_line, process_means
from .runner import PROBE_FAILED_FILE, UNSUPPORTED_FILE, slug
from .useful import useful_line, useful_summary

_TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


class CellFileError(ValueError):
    """A batch file that cannot be read as the JSON object ``repo run`` wrote."""


def _read_object(path: Path) -> dict[str, Any]:
    """The JSON object in ``path``, or a :class:`CellFileError` naming the file."""
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CellFileError(f"cannot read {path}: {exc}") from exc
    except (ValueError, RecursionError) as exc:  # JSONDecodeError, bad UTF-8, deep nesting
        raise CellFileError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(rec, dict):
        raise CellFileError(f"{path} must hold a JSON object")
    return rec


def _planned_cells(plan_path: Path) -> set[str]:
    """The cell names in ``plan.json``, or a :class:`CellFileError` when it holds no ``cells`` list of names."""
    cells = _read_object(plan_path).get("cells")
    if not isinstance(cells, list) or not all(isinstance(c, str) for c in cells):
        raise CellFileError(f"{plan_path} must hold a `cells` list of cell names")
    return set(cells)


_AGENT_KEYS = ("timed_out", "is_error", "over_budget", "cost_usd", "num_turns")
_AGENT_NUMBERS = ("cost_usd", "num_turns", *_TOKENS)


# keeps per-task deltas squared (variance in eval/stats.py mean_ci) and sums finite
_SAFE_MAGNITUDE = SCORE_BOUND


def _optional_number(value: object) -> bool:
    """True for None or a finite, non-bool number small enough that its squared deltas and sums stay finite."""
    return value is None or as_float(value, _SAFE_MAGNITUDE) is not None


def _skills_usable(skills: object) -> bool:
    """True when ``skills`` is absent, or a mapping holding the keys :func:`summarize` reads."""
    if skills is None:
        return True
    if not isinstance(skills, dict):
        return False
    if not skills or not skills.get("measured", True):
        return True
    needed = ["skill_invoked"] + (["skill_selected_correct"] if skills.get("expected_skill") else [])
    return all(k in skills for k in needed)


def _grade_usable(rec: dict[str, Any]) -> bool:
    """True when ``grade`` holds the keys :func:`summarize` reads for the cell's kind."""
    grade = rec.get("grade")
    if not isinstance(grade, dict) or any(k not in grade for k in ("status", "success")):
        return False
    if "score_task" in rec:
        return "score" in grade
    if not isinstance(grade.get("score_only"), bool):
        return False
    return "score" in grade or not grade["score_only"]


def _fail_unmeasurable_score(rec: dict[str, Any]) -> None:
    """Read a stored NaN, infinite or out-of-bound ``grade.score`` as the grader failure grading now records."""
    grade = rec.get("grade")
    if isinstance(grade, dict) and is_number(grade.get("score")) and not _optional_number(grade["score"]):
        reasons = grade.get("reasons")
        if not isinstance(reasons, list):
            reasons = []
        grade.update(status="grader_failure", success=False, score=None,
                     reasons=[*reasons, f"score {grade['score']!r} is not finite or exceeds {SCORE_BOUND:g}"])


# what a cell field of the wrong shape raises past _check_cell
_MALFORMED_CELL = (KeyError, TypeError, AttributeError, OverflowError, ValueError)


@contextmanager
def reading_cells(files: list[str]) -> Iterator[None]:
    """Re-raise a field of the wrong shape, read inside the block, as a :class:`CellFileError` naming ``files``."""
    try:
        yield
    except _MALFORMED_CELL as exc:
        raise CellFileError(f"a field of {', '.join(files)} has an unexpected shape "
                            f"({type(exc).__name__}: {exc})") from exc


def _match_usable(match: Any) -> bool:
    """True when ``match`` is a ``host_match`` the report can read: ``met`` and each field's ``met`` a bool or null."""
    if not isinstance(match, dict) or "met" not in match or not isinstance(match["met"], (bool, type(None))):
        return False
    fields = match.get("fields")
    return isinstance(fields, list) and all(
        isinstance(f, dict) and isinstance(f.get("field"), str) and isinstance(f.get("met"), (bool, type(None)))
        for f in fields)


def _check_host_fields(path: Path, rec: dict[str, Any]) -> None:
    """Raise a :class:`CellFileError` unless ``host_fingerprint`` is a string or null and ``host_match`` is usable."""
    if not isinstance(rec.get("host_fingerprint"), (str, type(None))):
        raise CellFileError(f"{path} has no usable `host_fingerprint`")
    if "host_match" in rec and not _match_usable(rec["host_match"]):
        raise CellFileError(f"{path} has no usable `host_match`")


def _check_cell(path: Path, rec: dict[str, Any]) -> None:
    """Raise a :class:`CellFileError` unless ``rec`` has the fields the report and compare read."""
    if not _grade_usable(rec) or not _optional_number(rec["grade"].get("score")):
        raise CellFileError(f"{path} has no usable `grade`")
    agent = rec.get("agent")
    if not isinstance(agent, dict) or any(k not in agent for k in _AGENT_KEYS):
        raise CellFileError(f"{path} has no usable `agent`")
    if not all(_optional_number(agent.get(k)) for k in _AGENT_NUMBERS):
        raise CellFileError(f"{path} has no usable `agent`")
    if not _optional_number(rec.get("score_max")):
        raise CellFileError(f"{path} has no usable `score_max`")
    if not _skills_usable(rec.get("skills")):
        raise CellFileError(f"{path} has no usable `skills`")
    if "score_task" in rec and not isinstance(rec["score_task"], bool):
        raise CellFileError(f"{path} has no usable `score_task`")
    for key in ("task", "arm", "model"):
        if not isinstance(rec.get(key), str):
            raise CellFileError(f"{path} has no usable `{key}`")
    _check_host_fields(path, rec)
    if "batch" in rec and not isinstance(rec["batch"], str):
        raise CellFileError(f"{path} has no usable `batch`")


def _cell_files(batch_dir: Path, name: str) -> list[Path]:
    """``batch_dir/<cell>/name`` for each cell that has it, sorted; a :class:`CellFileError` naming ``batch_dir`` when
    it cannot be listed (a missing one has no cell)."""
    try:
        return children_holding(batch_dir, "*", name)
    except OSError as exc:
        raise CellFileError(unlistable_message(batch_dir, exc)) from exc


def load_cells(batch_dir: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Finished cells (their ``result.json``) and the names of missing ones: not those the runner did not run
    (``unsupported.json``, ``probe_failed.json``)."""
    started = {p.parent.name for p in _cell_files(batch_dir, "meta.json")}  # first: it names a directory that cannot be listed
    plan_path = batch_dir / "_eval" / "plan.json"
    planned = _planned_cells(plan_path) if plan_path.is_file() else set()
    finished = []
    for path in _cell_files(batch_dir, "result.json"):
        rec = _read_object(path)
        _fail_unmeasurable_score(rec)
        _check_cell(path, rec)
        rec["cell"] = path.parent.name
        # The row's kind is the task's, not what its cells' grades say. The runner records it from the
        # eval dir's task.json; the cell's copy is in the run dir, which the grader could rewrite.
        with reading_cells([str(path)]):
            rec["score_task"] = bool(rec["score_task"] if "score_task" in rec else rec["grade"]["score_only"])
        finished.append(rec)
    done = {r["cell"] for r in finished}
    not_run = {p.parent.name for marker in (UNSUPPORTED_FILE, PROBE_FAILED_FILE) for p in _cell_files(batch_dir, marker)}
    return finished, sorted((planned | started) - done - not_run)


def _task_status(rec: dict[str, Any]) -> str:
    """The task's ``provenance.status`` as the host wrote it into the cell's result.json when the cell ran; unknown
    without one. Not read from the run dir's task.json: the grader had that dir read-write and could rewrite it."""
    status = rec.get("task_status")
    return status if status in STATUSES else UNKNOWN


def _row_status(recs: list[dict[str, Any]]) -> str:
    """The one status the row's cells recorded, or ``mixed`` when a resumed batch recorded more than one."""
    statuses = {_task_status(r) for r in recs}
    return statuses.pop() if len(statuses) == 1 else "mixed"


def refuse_mixed_executions(cells: list[dict[str, Any]], where: str) -> None:
    """One (batch, arm, model) ran with one execution: a ``--force`` run that stopped part way, or a harness
    binary replaced mid-batch, leaves two, and pooling them would blend two setups in one row."""
    seen: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    for rec in cells:
        ran = recorded_execution(rec).get("id")
        seen[(rec.get("batch", ""), rec["arm"], rec["model"])].add(ran if isinstance(ran, str) else "unrecorded")
    for (batch, arm, model), ids in sorted(seen.items()):
        if len(ids) > 1:
            raise CellFileError(f"{batch or where}: the cells of arm {arm}, model {model} ran with executions "
                                f"{', '.join(sorted(ids))}; rerun every arm and model of the batch with --force and the batch's --task and "
                                "--reps, so every cell has one execution, or use another --name")


def load_unsupported(batch_dir: Path) -> list[dict[str, Any]]:
    """Cells the runner did not run on a host that missed their task's ``host`` requirements."""
    return _marked_cells(batch_dir, UNSUPPORTED_FILE)


def load_probe_failed(batch_dir: Path) -> list[dict[str, Any]]:
    """Cells the runner did not run because the host probe failed for their task's ``host`` requirements."""
    return _marked_cells(batch_dir, PROBE_FAILED_FILE)


def _marked_cells(batch_dir: Path, marker: str) -> list[dict[str, Any]]:
    """The unfinished cells whose directory holds the runner's ``marker`` file, with what it records."""
    out = []
    for path in _cell_files(batch_dir, marker):
        if (path.parent / "result.json").is_file():
            continue
        rec = _read_object(path)
        out.append({"cell": path.parent.name, "task": rec.get("task"), "arm": rec.get("arm"),
                    "model": rec.get("model"), "reason": rec.get("reason")})
    return out


def _labelled_match(recs: list[dict[str, Any]]) -> dict[str, Any]:
    """``{"host_match": ...}`` for a labelled row: which of the task's host requirements its host missed."""
    labelled = [r["host_match"] for r in recs if isinstance(r.get("host_match"), dict)]
    if not labelled:
        return {}
    return {"host_match": {"met": labelled[0]["met"],
                           "unmet": [f["field"] for f in labelled[0]["fields"] if f["met"] is False]}}


def _skill_counts(recs: list[dict[str, Any]]) -> dict[str, Any]:
    used = [r["skills"] for r in recs if r.get("skills") and r["skills"].get("measured", True)]
    if not used:  # cells whose trace was unreadable are not counted: no rate from a missing measurement
        return {}
    out: dict[str, Any] = {"skill_measured": len(used), "skill_invoked": sum(bool(u["skill_invoked"]) for u in used)}
    expecting = [u for u in used if u.get("expected_skill")]  # a task naming no skill has nothing to select
    if expecting:
        out["skill_expected"] = len(expecting)
        out["skill_selected_correct"] = sum(bool(u["skill_selected_correct"]) for u in expecting)
    return out


_UNKNOWN: Any = object()  # a cell with no meta.json (never started) or an unreadable one: no host to name


def _started_host(meta_path: Path) -> Any:
    """The fingerprint of the host recorded in a started cell's ``meta.json`` (``None``: none was probed)."""
    if not meta_path.is_file():
        return _UNKNOWN
    try:
        meta = _read_object(meta_path)
    except CellFileError:
        return _UNKNOWN
    host = meta.get("host")
    if host is not None and not (isinstance(host, dict) and isinstance(host.get("collectors") or {}, dict)):
        return _UNKNOWN  # a host that fingerprint_id cannot read names no row
    if host is None or not host.get("collectors"):
        return None  # facts from before the collectors: the cell's result.json carries no fingerprint either
    return fingerprint_id(host)


def _unplace_rowless(missing_by: dict[tuple[str, str, str, str | None], int],
                     groups: dict[Any, list[dict[str, Any]]], unplaced: dict[tuple[str, str, str], int]) -> None:
    """A missing cell whose host has no finished row follows the same placement rule as an unstarted cell."""
    row_keys = {(g[0], _cell_arm(g[1]), _cell_model(g[2]), g[3]) for g in groups}
    for k in [k for k in missing_by if k not in row_keys]:
        unplaced[(k[0], k[1], k[2])] += missing_by.pop(k)


def _row_missing(missing_by: dict[tuple[str, str, str, str | None], int], unplaced: dict[tuple[str, str, str], int],
                 hosts_of: dict[tuple[str, str, str], int], key: tuple[str, str, str, str | None]) -> int:
    """Missing cells of one host row: those that ran on its host, and the unplaced ones when it is the only row."""
    slug_key = (key[0], _cell_arm(key[1]), _cell_model(key[2]))
    count = missing_by.get((*slug_key, key[3]), 0)
    if hosts_of[slug_key] == 1:
        count += unplaced.get(slug_key, 0)
    return count


def summarize(batch_dir: Path) -> dict[str, Any]:
    cells, missing = load_cells(batch_dir)
    # one directory is one batch: the rows below pool by task, arm and model, so the batch name cannot split them
    refuse_mixed_executions([{**c, "batch": ""} for c in cells], str(batch_dir))
    # One row per (task, arm, model) and host fingerprint: cells run on different hosts never pool in a row.
    groups: dict[tuple[str, str, str, str | None], list[dict[str, Any]]] = defaultdict(list)
    for rec in cells:
        groups[(rec["task"], rec["arm"], rec["model"], rec.get("host_fingerprint"))].append(rec)
    # A missing cell that started has its host in meta.json and counts on that host's row. One that never
    # started has none: it counts on a row only when its (task, arm, model) has a single host row.
    missing_by: dict[tuple[str, str, str, str | None], int] = defaultdict(int)
    unplaced: dict[tuple[str, str, str], int] = defaultdict(int)
    for name in missing:
        parts = name.split("__")
        if len(parts) == 4:
            host = _started_host(batch_dir / name / "meta.json")
            if host is _UNKNOWN:
                unplaced[(parts[0], parts[1], parts[2])] += 1
            else:
                missing_by[(parts[0], parts[1], parts[2], host)] += 1
    hosts_of: dict[tuple[str, str, str], int] = defaultdict(int)
    for g in groups:
        hosts_of[(g[0], _cell_arm(g[1]), _cell_model(g[2]))] += 1
    _unplace_rowless(missing_by, groups, unplaced)
    rows = []
    for key in sorted(groups, key=lambda k: (k[0], k[1], k[2], k[3] or "")):
        recs = groups[key]
        with reading_cells([str(batch_dir / r["cell"] / "result.json") for r in recs]):
            n = len(recs)
            failures = sum(r["grade"]["status"] == "grader_failure" for r in recs)
            score_only = any(r["score_task"] for r in recs)
            row: dict[str, Any] = {"task": key[0], "arm": key[1], "model": key[2], "n": n,
                                   "status": _row_status(recs),
                                   "grader_failures": failures,
                                   "agent_timeouts": sum(bool(r["agent"]["timed_out"]) for r in recs),
                                   "agent_errors": sum(bool(r["agent"]["is_error"]) for r in recs),
                                   "over_budget": sum(bool(r["agent"]["over_budget"]) for r in recs),
                                   "cost_unknown": sum(r["agent"]["cost_usd"] is None for r in recs),
                                   "missing": _row_missing(missing_by, unplaced, hosts_of, key),
                                   "cost_usd": _mean([r["agent"]["cost_usd"] for r in recs], off_zero=True),
                                   "total_cost_usd": round(sum(r["agent"]["cost_usd"] or 0 for r in recs), 6),
                                   "turns": _mean([r["agent"]["num_turns"] for r in recs]),
                                   "process": process_means(recs),
                                   **{k: _mean([r["agent"].get(k) for r in recs]) for k in _TOKENS},
                                   "networks": sorted({str(r["agent"].get("network")) for r in recs}),
                                   "model_resolved": sorted({m for r in recs for m in resolved_models(r)})}
            row["host_fingerprint"] = key[3]
            row.update(_labelled_match(recs))
            uptake = uptake_counts(recs)
            if uptake is not None:
                row["uptake"] = uptake
            first = useful_summary(recs)
            if first is not None:
                row["first_useful"] = first
            if score_only:
                scores = [0.0 if r["grade"]["status"] == "grader_failure" else r["grade"]["score"] for r in recs]
                row.update(kind="score", score=_mean([0.0 if s is None else s for s in scores], off_zero=True))
            else:
                wins = sum(bool(r["grade"]["success"]) for r in recs)
                row.update(kind="gate", successes=wins, success_rate=round(wins / n, 4), ci95=wilson_interval(wins, n))
            row.update(_skill_counts(recs))
            row["parse_errors"] = sum(r["grade"]["status"] != "grader_failure"  # counted in grader_failures
                                      and _metrics(batch_dir / r["cell"]).get("parse_error") is True for r in recs)
            rows.append(row)
    return {"batch": str(batch_dir), "cells": len(cells), "missing": missing, "rows": rows,
            "unsupported": load_unsupported(batch_dir),
            "probe_failed": load_probe_failed(batch_dir),
            "total_cost_usd": round(sum(r["agent"]["cost_usd"] or 0 for r in cells), 6),
            "unproxied_network": sorted({str(r["agent"].get("network")) for r in cells} - {"none", PROXIED_NETWORK}),
            "model_mismatch": model_mismatch(cells)}


def _format_score(value: float) -> str:
    """``value`` at 2 decimals; a non-zero value that would print as ``0.00`` gets 2 significant digits."""
    text = f"{value:.2f}"
    return f"{value:.2g}" if value and float(text) == 0 else text


def format_report(summary: dict[str, Any]) -> str:
    rows = summary["rows"]
    width = max([len(r["task"]) for r in rows] + [4])
    arm_w = max([len(r["arm"]) for r in rows] + [3])
    model_w = max([len(r["model"]) for r in rows] + [5])
    head = (f"{'task':<{width}}  {'arm':<{arm_w}}  {'model':<{model_w}}  {'n':>3}  {'result':<22}  "
            f"{'grader_fail':>11}  {'missing':>7}  {'cost':>8}  {'turns':>6}  {'status':<9}")
    lines = [f"{summary['batch']}: {summary['cells']} finished cells, {len(summary['missing'])} missing, "
             f"${summary['total_cost_usd']:.4f}", head]
    for r in rows:
        if r["kind"] == "gate":
            lo, hi = r["ci95"]
            result = f"{r['successes']}/{r['n']} pass [{lo:.2f}, {hi:.2f}]"
        else:
            result = "score -" if r["score"] is None else f"score {_format_score(r['score'])}"
        cost = "-" if r["cost_usd"] is None else f"{r['cost_usd']:.4f}"
        turns = "-" if r["turns"] is None else f"{r['turns']:.1f}"
        lines.append(f"{r['task']:<{width}}  {r['arm']:<{arm_w}}  {r['model']:<{model_w}}  {r['n']:>3}  "
                     f"{result:<22}  {r['grader_failures']:>11}  {r['missing']:>7}  {cost:>8}  {turns:>6}  "
                     f"{r['status']:<9}")
        notes = _row_notes(r)
        if notes:
            lines.append(" " * (width + 2) + "  " + ", ".join(notes))
        lines += process_line(r.get("process"), width)
        lines += useful_line(r.get("first_useful"), width)
    if summary["missing"]:
        shown = summary["missing"][:10]
        lines.append("missing (no result.json; rerun the batch): " + ", ".join(shown)
                     + (f" and {len(summary['missing']) - len(shown)} more" if len(summary["missing"]) > 10 else ""))
    lines += _not_run_lines(summary.get("unsupported", []), "unsupported (not run, not failed)")
    lines += _not_run_lines(summary.get("probe_failed", []), "probe failed (not run; rerun on a host whose probe works)")
    if summary["unproxied_network"]:
        lines.append("warning: agents ran with network " + ", ".join(summary["unproxied_network"])
                     + " instead of the egress proxy (not implemented); their commands could reach any host")
    lines += [f"warning: {w}" for w in mismatch_warnings(summary["model_mismatch"])]
    return "\n".join(lines)


def _row_notes(r: dict[str, Any]) -> list[str]:
    noted = ("agent_timeouts", "agent_errors", "over_budget", "cost_unknown")
    notes = [f"{r[k]} {k.replace('_', ' ')}" for k in noted if r[k]]
    if r.get("parse_errors"):  # the grader ran; the agent's findings JSON is what failed
        counted = "scored 0" if r["kind"] == "score" else "counted as failed"
        notes.append(f"{r['parse_errors']} agent answer(s) whose findings JSON did not parse ({counted})")
    notes += [f"{r[k]}/{r[d]} {k.replace('_', ' ')}"
              for k, d in (("skill_invoked", "skill_measured"), ("skill_selected_correct", "skill_expected"))
              if k in r]
    if "uptake" in r:
        notes.append(f"arm's additions used in {r['uptake']['used']}/{r['uptake']['cells']} cell(s)"
                     + unmeasured_note(r["uptake"]))
    if "host_match" in r:
        match = r["host_match"]
        what = "met" if match["met"] is True else f"unmet: {', '.join(match['unmet'])}" if match["met"] is False \
            else "undecided"
        notes.append(f"host {r['host_fingerprint']} (labelled, {what})")
    elif r.get("host_fingerprint"):
        notes.append(f"host {r['host_fingerprint']}")
    return notes


def _grade_doc(cell_dir: Path) -> dict[str, Any]:
    """The cell's ``grade.json``, read as the grader's host reads it; empty when it is missing, not a regular
    file, too deep to parse or not a JSON object (a grader failure says why)."""
    doc, _ = read_grade_json(cell_dir / "grade.json")
    return doc if isinstance(doc, dict) else {}


def _metrics(cell_dir: Path) -> dict[str, Any]:
    found = _grade_doc(cell_dir).get("metrics")
    return found if isinstance(found, dict) else {}


REPLAY = "dokimi:review_replay"


def replay_skip(cell_dir: Path, status: Any, grade: dict[str, Any] | None = None) -> str | None:
    """Why :func:`load_hits` reads no pair of a cell (``other_grader``, ``grader_failure`` or ``without_matches``:
    no ``matches`` list and not a parse error), so ``repo hits judge`` never judges it; ``None`` when it is read."""
    grade = _grade_doc(cell_dir) if grade is None else grade
    if grade.get("grader") != REPLAY:
        return "other_grader"
    if status == "grader_failure":  # the table scores this cell 0: no hit is credited to it
        return "grader_failure"
    details, metrics = grade.get("details"), grade.get("metrics")
    matches = details.get("matches") if isinstance(details, dict) else None
    unparsed = isinstance(metrics, dict) and metrics.get("parse_error") is True  # a measured 0 the mean keeps
    return None if isinstance(matches, list) or unparsed else "without_matches"


def load_hits(batch_dir: Path) -> dict[str, Any]:
    """``repo report --hits``: each credited pair of the batch's ``dokimi:review_replay`` cells, from their
    ``grade.json`` ``details.matches``, by task, arm, model and rep. ``replay_cells`` counts the cells whose
    ``grade.json`` names that grader; ``without_matches`` those graded before ``matches`` was recorded;
    ``grader_failures`` those ``result.json`` calls a grader failure. ``cells`` lists the cells whose ``matches``
    was read, a credited pair or none, and those whose answer had no findings JSON (``parse_error``: no pair,
    recall 0), with their ``n_threads`` and ``recall`` from ``grade.json``."""
    cells, _ = load_cells(batch_dir)
    bad = next((r for r in cells if not isinstance(r.get("rep"), int)), None)  # load_cells checks the rest of the key
    if bad is not None:
        raise CellFileError(f"{batch_dir / bad['cell'] / 'result.json'} has no usable `rep`")
    hits: list[dict[str, Any]] = []
    read: list[dict[str, Any]] = []
    replay = without = failed = 0
    for rec in sorted(cells, key=lambda r: (r["task"], r["arm"], r["model"], r["rep"])):
        grade = _grade_doc(batch_dir / rec["cell"])
        skip = replay_skip(batch_dir / rec["cell"], rec["grade"]["status"], grade)
        if skip == "other_grader":
            continue
        replay += 1
        if skip == "grader_failure":
            failed += 1
            continue
        details = grade.get("details")
        details = details if isinstance(details, dict) else {}
        matches = details.get("matches")
        metrics = grade.get("metrics")
        metrics = metrics if isinstance(metrics, dict) else {}
        unparsed = metrics.get("parse_error") is True  # no findings JSON: a measured 0 that the arm's mean keeps
        if skip:  # a grader error credits no thread: nothing is missing
            without += "threads_hit" in details
            continue
        key = {"task": rec["task"], "arm": rec["arm"], "model": rec["model"], "rep": rec["rep"], "cell": rec["cell"]}
        read.append({**key, "n_threads": metrics.get("n_threads"), "recall": metrics.get("recall"),
                     "parse_error": unparsed})
        matches = matches if isinstance(matches, list) else []
        hits += [{**m, **key} for m in matches if isinstance(m, dict)]  # result.json's key wins over a match's
    return {"batch": str(batch_dir), "replay_cells": replay, "without_matches": without,
            "grader_failures": failed, "cells": read, "hits": hits}


def format_hits(found: dict[str, Any], width: int = 100) -> str:
    """Two lines per credited pair: the thread and its comment, then the finding that hit it."""
    if not found["replay_cells"]:
        return f"{found['batch']}: no {REPLAY} cell"
    lines = [f"{found['batch']}: {len(found['hits'])} credited hit(s) in {found['replay_cells']} {REPLAY} cell(s)"]
    task = cell = None
    for h in found["hits"]:
        if h["task"] != task:
            task = h["task"]
            lines.append(str(task))
        if h["cell"] != cell:
            cell = h["cell"]
            lines.append(f"  {h['arm']}  {h['model']}  r{h['rep']}")
        lines.append(f"    {h.get('thread')} {h.get('thread_file')}:{h.get('thread_line')}  "
                     + _one_line(h.get("comment"), width))
        lines.append(f"      finding {h.get('finding')} {h.get('file')}:{h.get('line')} {h.get('severity')}, "
                     f"{h.get('distance')} line(s) away: " + _one_line(h.get("message"), width))
    if found["without_matches"]:
        lines.append(f"{found['without_matches']} cell(s) graded without hit details")
    return "\n".join(lines)


def _one_line(text: Any, width: int) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= width else flat[:width - 3] + "..."


def _not_run_lines(cells: list[dict[str, Any]], label: str) -> list[str]:
    by_task: dict[tuple[str, str], int] = defaultdict(int)
    for u in cells:
        by_task[(str(u["task"]), str(u["reason"]))] += 1
    return [f"{label}: {task}, {n} cell(s): {reason}"
            for (task, reason), n in sorted(by_task.items())]


def unmeasured_note(u: dict[str, int]) -> str:
    """What to append to a ``used/cells`` count when some cells left no trace to measure."""
    return f" (warning: {u['unmeasured']} more cell(s) left no trace to measure)" if u.get("unmeasured") else ""


def uptake_counts(recs: list[dict[str, Any]]) -> dict[str, int] | None:
    """``cells`` with a measured ``uptake`` and how many of them ``used`` what the arm added; ``None`` when no
    cell's arm added anything to use."""
    found = [r["uptake"] for r in recs if isinstance(r.get("uptake"), dict)]
    if not found:
        return None
    measured = [u for u in found if u.get("measured")]
    return {"cells": len(measured), "used": sum(bool(u.get("used")) for u in measured),
            "unmeasured": len(found) - len(measured)}


def resolved_models(rec: dict[str, Any]) -> list[str]:
    """The models a cell's trace says answered it (``model_resolved``); empty when the trace could not tell."""
    found = rec.get("model_resolved")
    return [found] if isinstance(found, str) else [str(m) for m in found] if isinstance(found, list) else []


def model_mismatch(cells: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Requested model -> the other models that answered its cells."""
    out: dict[str, set[str]] = defaultdict(set)
    for rec in cells:
        out[rec["model"]] |= {m for m in resolved_models(rec) if not same_model(rec["model"], m)}
    return {k: sorted(v) for k, v in sorted(out.items()) if v}


def mismatch_warnings(mismatch: dict[str, list[str]]) -> list[str]:
    return [f"cells run with model {model} were answered by {', '.join(found)}; check the harness's model aliases"
            for model, found in mismatch.items()]


def _cell_arm(arm: str) -> str:
    return slug(arm.replace(":", "-"))


def _cell_model(model: str) -> str:
    return slug(model)


def _mean(values: list[Any], *, off_zero: bool = False) -> float | None:
    """Mean at 4 places; with ``off_zero``, 2 significant digits where 4 places would give 0.0."""
    nums = [float(v) for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if not nums:
        return None
    mean = sum(nums) / len(nums)
    return round_off_zero(mean, 4) if off_zero else round(mean, 4)
