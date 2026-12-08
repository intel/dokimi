# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The text table of a reach payload and the checks a saved one passes before it is shown, kept apart from the
probe so ``reach.py`` stays under its size cap; ``reach`` re-exports the public names."""

from __future__ import annotations

from typing import Any

from .reach_overlays import overlay_lines

PROSE_LIMIT = 8


def saved_gaps(payload: dict[str, Any], fmt: str) -> list[str]:
    """The fields a saved probe must carry to be rendered as ``fmt``: the schema leaves them optional."""
    if fmt == "receipt":
        return [key for key in ("salt", "generated_at") if key not in payload]
    return [] if "matrix" in payload["summary"] else ["summary.matrix"]


_SHORT = {"loaded": "L", "truncated": "T", "fetched": "F", "held": "H", "not_loaded": ".", "error": "E"}  # a cell -> its letter


def saved_matrix_problem(payload: dict[str, Any]) -> str | None:
    """What keeps a saved ``summary.matrix`` from rendering: a scenario's ``reps`` that is not a list of rows, a rep
    whose ``prose`` is not a word count, a row that is not an object, or a cell that is not one of the classes the table shows (format_matrix would raise on
    any). None when every cell can be shown."""
    for s in payload.get("scenarios") or []:  # schema-optional: a scenario of a --reps run lists its reps' rows
        reps = s.get("reps") if isinstance(s, dict) else None
        if reps is not None and not (isinstance(reps, list) and all(isinstance(r, dict) for r in reps)):
            return f"scenario {s.get('id')!r} has reps {reps!r}, not a list of rep rows"
        for k, r in enumerate(reps or [], 1):  # the schema leaves a rep row open; its prose is compared as a number
            prose = r.get("prose")
            if prose is not None and (isinstance(prose, bool) or not isinstance(prose, int)):
                return f"scenario {s.get('id')!r} rep {k} has prose {prose!r}, not a word count"
    matrix = payload["summary"]["matrix"]
    if not isinstance(matrix, dict):
        return "summary.matrix is not an object"
    for path, row in matrix.items():
        if not isinstance(row, dict):
            return f"summary.matrix[{path!r}] is not an object"
        for scenario, cell in row.items():
            if not isinstance(cell, str) or cell not in _SHORT:
                return f"summary.matrix[{path!r}][{scenario!r}] is {cell!r}, not a reach class"
    return None


def _run_lines(payload: dict[str, Any]) -> list[str]:
    """The lines of --reps (a split line per cell whose reps disagreed) and of --approve-external-imports."""
    lines: list[str] = []
    if payload.get("reps"):
        lines.append(f"each cell is the majority of {payload['reps']} reps")
        lines += [f"split: {r['file']} in {r['scenario']}: {r['class']} by {r['agreement']:.0%} of "
                  f"{', '.join(r['reps']) if r.get('reps') else 'reps not saved'}"
                  for r in payload["records"] if r.get("agreement", 1) < 1]
    lines += [f"confirmed: {r['file']} in {r['scenario']} is {r['class']} over {len(r.get('reps') or [1])} runs "
              "(it contradicted the profile's rules)" for r in payload["records"] if r.get("confirmed")]
    if payload.get("external_imports_approved"):
        lines.append("note: external imports were pre-approved (--approve-external-imports)")
    return lines


def _scenario_lines(payload: dict[str, Any], s: dict[str, Any]) -> list[str]:
    """A scenario's lines under the table: its shadow file, errors, prose warnings, miscopies and unknown tokens."""
    lines: list[str] = []
    if s.get("shadow"):  # schema-optional: only a shadow scenario has one
        lines.append(f"shadow file of {s['id']}: {s['shadow']['path']} (written for this scenario only) "
                     f"{s['shadow']['class']}")
    if s["error"]:
        lines.append(f"error in {s['id']}: {s['error']}")
    reps = s.get("reps") or []  # schema-optional: a scenario of a --reps run; a cell rests on its usable reps
    lines += [f"error in {s['id']} rep {k}/{len(reps)}: {r['error']}" for k, r in enumerate(reps, 1)
              if r.get("error") and not s["error"]]
    if (s.get("prose") or 0) > PROSE_LIMIT:
        lines.append(f"warning: {s['id']} answered with {s['prose']} words besides tokens; "
                     "read its trace before trusting its not_loaded cells")
    late = [r.get("prose") or 0 for r in reps[payload.get("reps") or 1:]]  # its --confirm-surprises runs
    if late and max(late) > PROSE_LIMIT:
        lines.append(f"warning: a confirmation run of {s['id']} answered with {max(late)} words besides tokens; "
                     "read its trace before trusting its confirmed not_loaded cells")
    if s.get("recovered"):  # schema-optional
        lines.append(f"miscopied tokens in {s['id']}, matched to their file: "
                     + ", ".join(f"{seen!r} as {t}" for t, seen in s["recovered"].items()))
    if s.get("unknown"):  # schema-optional: a scenario saved without it reports no unknown tokens
        lines.append(f"unknown tokens in {s['id']}: {', '.join(s['unknown'])}")
    return lines


def format_matrix(payload: dict[str, Any]) -> str:
    """A plain-text table: one row per guidance file, one column per scenario."""
    short = _SHORT
    ids = [s["id"] for s in payload["scenarios"]]
    label = {f["path"]: " = ".join([f["path"], ", ".join(f["aliases"])]) if f.get("aliases") else f["path"]
             for f in payload["files"]}
    width = max([len(v) for v in label.values()] + [4])
    lines = [f"{payload['harness']['name']} {payload['harness']['version']}  model={payload['model']}"
             f"  cost=${payload['summary']['cost_usd']:.4f}"]
    lines += [f"  [{i}] {sid}" for i, sid in enumerate(ids)]
    lines.append(" " * (width + 2) + " ".join(f"{i:>2}" for i in range(len(ids))))
    for f in payload["files"]:
        row = payload["summary"]["matrix"].get(f["path"], {})
        lines.append(f"{label[f['path']]:<{width}}  " + " ".join(f"{short[row.get(s, 'error')]:>2}" for s in ids))
    lines.append("L loaded  T truncated  F fetched (after a tool read)  H held (an external import awaiting the "
                 "one-time approval)  . not loaded  E error")
    lines += _run_lines(payload)
    lines += overlay_lines(payload, PROSE_LIMIT)
    if any(f.get("alias_kind") == "copy" for f in payload["files"]):
        lines.append("note: the paths after = are copies, not links (this OS refused a symlink); "
                     "a harness that skips symlinks would still load them")
    for u in payload.get("unresolved", []):
        lines.append(f"not probed: {u['path']} ({u['reason']})")
    for s in payload["scenarios"]:
        lines += _scenario_lines(payload, s)
    return "\n".join(lines)
