# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Score recorded routing decisions separately from handoffs and checked outcomes."""

from __future__ import annotations

import math
from collections import Counter
from graphlib import CycleError, TopologicalSorter

from dokimi.artifacts import ArtifactValidationError, validate_artifact
from dokimi.files import InputError, read_json_input

from .compare import identity

_RESOURCES = ("input_tokens", "output_tokens", "turns", "seconds", "cost_usd")
_GRADES = ("selection", "dispatch", "passed", "format_ok")


def _catalog(entries: list[dict]) -> dict[str, str]:
    kinds = {entry["id"]: entry["kind"] for entry in entries}
    if len(kinds) != len(entries):
        raise InputError("duplicate catalog ID")
    graph: TopologicalSorter[str] = TopologicalSorter()
    for entry in entries:
        if "parent" in entry:
            if entry["parent"] not in kinds:
                raise InputError("unknown catalog parent")
            graph.add(entry["id"], entry["parent"])
    try:
        graph.prepare()
    except CycleError as exc:
        raise InputError("catalog parent cycle") from exc
    return kinds


def _contract(row: dict) -> tuple:
    eligible = frozenset(row["eligible"])
    return row.get("family"), eligible, not eligible or row.get("allow_abstain", False)


def _check_ids(row: dict, kinds: dict[str, str]) -> None:
    dispatch = row.get("dispatch") or {}
    ids = {*row["eligible"], *(row["visible"] or []), row.get("chosen"),
           dispatch.get("requested"), dispatch.get("resolved")}
    if ids - kinds.keys() - {None}:
        raise InputError(f"unknown catalog ID for {identity(row)}")
    if not row["eligible"] and row.get("allow_abstain") is False:
        raise InputError("an empty eligible set requires abstention")


def _check(study: dict) -> dict[str, str]:
    kinds = _catalog(study["catalog"])
    cases = set()
    contracts: dict[str, tuple] = {}
    for row in study["rows"]:
        _check_ids(row, kinds)
        case = identity(row)
        if case in cases:
            raise InputError(f"duplicate routing case {case}")
        cases.add(case)
        if contracts.setdefault(row["task"], _contract(row)) != _contract(row):
            raise InputError(f"task contract changed for {case}")
        for key in _RESOURCES:
            if row.get(key) is not None and not math.isfinite(row[key]):
                raise InputError(f"nonfinite {key} for {case}")
    return kinds


def _load(path: str) -> dict:
    study = read_json_input(path)
    if not isinstance(study, dict):
        raise InputError(f"{path}: expected a routing_study.v1 object")
    try:
        validate_artifact("routing_study", study)
        kinds = _check(study)
    except (ArtifactValidationError, InputError) as exc:
        raise InputError(f"{path}: {exc}") from exc
    return {**study, "kinds": kinds}


def _selection(row: dict) -> bool | None:
    if row["decision"] == "selected":
        return row["chosen"] in row["eligible"]
    if row["decision"] == "abstain":
        return not row["eligible"] or row.get("allow_abstain", False)
    return None


def _dispatch(row: dict) -> bool | None:
    event = row.get("dispatch")
    if event is None:
        return True if "dispatch" in row and not row["eligible"] else None
    if event["requested"] not in row["eligible"] or event["accepted"] is False:
        return False
    if event["resolved"] is None:
        return None
    if event["resolved"] not in row["eligible"]:
        return False
    return event["accepted"]


def _exposed(row: dict) -> bool | None:
    if not row["eligible"] or row["visible"] is None:
        return None
    return bool(set(row["eligible"]).intersection(row["visible"]))


def _grade(row: dict) -> dict:
    return {"selection": _selection(row), "dispatch": _dispatch(row),
            "passed": row.get("passed"), "format_ok": row.get("format_ok")}


def _summary(values: list) -> dict:
    correct, incorrect = values.count(True), values.count(False)
    known = correct + incorrect
    return {"correct": correct, "incorrect": incorrect, "unknown": len(values) - known,
            "rate": correct / known if known else None}


def _confusions(rows: list[dict]) -> list[dict]:
    pairs = Counter((tuple(sorted(r["eligible"])), r["chosen"]) for r in rows if _selection(r) is False
                    and "chosen" in r)
    return [{"eligible": list(ids), "chosen": chosen, "count": pairs[ids, chosen]}
            for ids, chosen in sorted(pairs)]


def _resource(rows: list[dict], key: str) -> dict:
    values = [r[key] for r in rows if r.get(key) is not None]
    return {"observed": len(values), "total": sum(values) if len(values) == len(rows) else None}


def _metrics(rows: list[dict]) -> dict:
    grades = [_grade(r) for r in rows]
    controls = [r for r in rows if not r["eligible"]]
    attempts = [r["dispatch"] for r in rows if r.get("dispatch")]
    visible = [r for r in rows if _exposed(r)]
    return {
        "assigned": len(rows), "no_match": len(controls),
        "no_match_format": _summary([r.get("format_ok") for r in controls]),
        "no_match_selection": _summary([_selection(r) for r in controls]),
        "no_match_dispatch_observed": sum("dispatch" in r for r in controls),
        "unwanted_selections": sum("chosen" in r for r in controls),
        "unwanted_dispatches": sum(bool(r.get("dispatch")) for r in controls),
        "decisions": dict(Counter(r["decision"] for r in rows)),
        "discovery_misses": sum(_exposed(r) is False for r in rows),
        "selection_when_visible": _summary([_selection(r) for r in visible]),
        "dispatches": len(attempts), "no_dispatch": sum("dispatch" in r and r["dispatch"] is None for r in rows),
        "acceptance": _summary([event["accepted"] for event in attempts]),
        "confusions": _confusions(rows),
        "resources": {key: _resource(rows, key) for key in _RESOURCES},
        **{key: _summary([grade[key] for grade in grades]) for key in _GRADES},
    }


def _changes(pairs: list[tuple], key: str) -> dict:
    result: dict[str, list] = {"gains": [], "losses": [], "unknown": []}
    for case, before, after in pairs:
        if before[key] is None or after[key] is None:
            result["unknown"].append(case)
        elif before[key] != after[key]:
            result["gains" if after[key] else "losses"].append(case)
    return result


def _position(row: dict) -> int | None:
    if row.get("chosen") in (row["visible"] or []):
        return row["visible"].index(row["chosen"]) + 1
    return None


def _compare(base: dict, study: dict) -> dict:
    if base["protocol"] != study["protocol"] or base["kinds"] != study["kinds"]:
        raise InputError("routing protocol, catalog IDs and kinds must match")
    left = {identity(r): r for r in base["rows"]}
    right = {identity(r): r for r in study["rows"]}
    pairs, switches = [], []
    for case in sorted(left.keys() & right.keys()):
        a, b = left[case], right[case]
        if _contract(a) != _contract(b):
            raise InputError(f"task contract changed for {case}")
        pairs.append((case, _grade(a), _grade(b)))
        if (a["decision"], a.get("chosen"), _position(a)) != (b["decision"], b.get("chosen"), _position(b)):
            switches.append({"case": case, "from": a.get("chosen"), "to": b.get("chosen"),
                             "before": a["decision"], "after": b["decision"],
                             "old_position": _position(a), "new_position": _position(b)})
    return {"baseline": base["variant"], "pairs": len(pairs), "unpaired": sorted(left.keys() ^ right.keys()),
            "switches": switches, **{key: _changes(pairs, key) for key in _GRADES}}


def report(path: str, baseline: str | None) -> dict:
    study = _load(path)
    rows = study["rows"]
    models = sorted({r["model"] for r in rows})
    result = {"protocol": study["protocol"], "variant": study["variant"], "all": _metrics(rows),
              "models": {m: _metrics([r for r in rows if r["model"] == m]) for m in models}}
    if baseline is not None:
        result["comparison"] = _compare(_load(baseline), study)
    return result
