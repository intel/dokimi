# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The text table of a reach payload and the checks a saved one passes before it is shown, kept apart from the
probe so ``reach.py`` stays under its size cap; ``reach`` re-exports the public names."""

from __future__ import annotations

from typing import Any

PROSE_LIMIT = 8


def _own_overlay_note(payload: dict[str, Any], overlays: dict[str, Any]) -> str:
    """A "not loaded" note needs a usable negative record and no error: an errored scenario says nothing about loading."""
    group = {f["path"]: (f["path"], *f.get("aliases", ())) for f in payload["files"]}
    own = set(overlays["own_files"])
    own_records = [r for r in payload["records"] if own & set(group.get(r["file"], (r["file"],)))]
    seen = {r["class"] for r in own_records}
    probed = {r["scenario"] for r in own_records}
    # a scenario that errored, or answered with prose (a refusal), says nothing about what it loaded
    usable = {s["id"] for s in payload["scenarios"] if not s.get("error") and (s.get("prose") or 0) <= PROSE_LIMIT}
    negative = {r["class"] for r in own_records if r["scenario"] in usable}
    files = ", ".join(overlays["own_files"])
    # a usable negative in one scenario does not clear a refusal in another: every probed scenario must be usable
    if "not_loaded" in negative and "error" not in seen and probed <= usable:
        return f"note: no {overlays['own']} overlay ({files}) was loaded in any scenario"
    return f"note: could not determine whether the {overlays['own']} overlay ({files}) was loaded"


def saved_gaps(payload: dict[str, Any], fmt: str) -> list[str]:
    """The fields a saved probe must carry to be rendered as ``fmt``: the schema leaves them optional."""
    if fmt == "receipt":
        return [key for key in ("salt", "generated_at") if key not in payload]
    return [] if "matrix" in payload["summary"] else ["summary.matrix"]


_SHORT = {"loaded": "L", "truncated": "T", "fetched": "F", "held": "H", "not_loaded": ".", "error": "E"}  # a cell -> its letter


def saved_matrix_problem(payload: dict[str, Any]) -> str | None:
    """What keeps a saved ``summary.matrix`` from rendering: a row that is not an object, or a cell that is not one of
    the classes the table shows (format_matrix would raise on either). None when every cell can be shown."""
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


def _overlay_lines(payload: dict[str, Any]) -> list[str]:
    """The overlay lines of the table: a ``finding:`` per foreign overlay that loaded, and the own-overlay note."""
    lines: list[str] = []
    overlays = payload.get("overlays") or {}
    for path, seen in (overlays.get("cross_loaded") or {}).items():
        where = ", ".join(f"{sid} ({cls})" for sid, cls in seen.items())
        lines.append(f"finding: {path}, an overlay for another agent, was loaded by {payload['harness']['name']} in {where}")
    own_ambiguous = set(overlays.get("own_files") or ()) & set(overlays.get("ambiguous") or ())
    if overlays.get("own_files") and not overlays.get("own_loaded") and not own_ambiguous:
        lines.append(_own_overlay_note(payload, overlays))
    return lines


def _run_lines(payload: dict[str, Any]) -> list[str]:
    """The lines of --reps (a split line per cell whose reps disagreed) and of --approve-external-imports."""
    lines: list[str] = []
    if payload.get("reps"):
        lines.append(f"each cell is the majority of {payload['reps']} reps")
        lines += [f"split: {r['file']} in {r['scenario']}: {r['class']} by {r['agreement']:.0%} of "
                  f"{', '.join(r['reps'])}" for r in payload["records"] if r.get("agreement", 1) < 1]
    lines += [f"confirmed: {r['file']} in {r['scenario']} is {r['class']} over {len(r.get('reps') or [1])} runs "
              "(it contradicted the profile's rules)" for r in payload["records"] if r.get("confirmed")]
    if payload.get("external_imports_approved"):
        lines.append("note: external imports were pre-approved (--approve-external-imports)")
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
    lines += _overlay_lines(payload)
    if any(f.get("alias_kind") == "copy" for f in payload["files"]):
        lines.append("note: the paths after = are copies, not links (this OS refused a symlink); "
                     "a harness that skips symlinks would still load them")
    for u in payload.get("unresolved", []):
        lines.append(f"not probed: {u['path']} ({u['reason']})")
    for s in payload["scenarios"]:
        if s.get("shadow"):  # schema-optional: only a shadow scenario has one
            lines.append(f"shadow file of {s['id']}: {s['shadow']['path']} (written for this scenario only) "
                         f"{s['shadow']['class']}")
        if s["error"]:
            lines.append(f"error in {s['id']}: {s['error']}")
        if (s.get("prose") or 0) > PROSE_LIMIT:
            lines.append(f"warning: {s['id']} answered with {s['prose']} words besides tokens; "
                         "read its trace before trusting its not_loaded cells")
        if s.get("unknown"):  # schema-optional: a scenario saved without it reports no unknown tokens
            lines.append(f"unknown tokens in {s['id']}: {', '.join(s['unknown'])}")
    return "\n".join(lines)
