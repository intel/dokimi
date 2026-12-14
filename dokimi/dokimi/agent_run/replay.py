# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Read the archived pilot's checker verdicts and reproduce its published Usage metric."""

from __future__ import annotations

import ast
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from dokimi.digest_entries import children_holding, unlistable_message
from dokimi.files import InputError

from .scoring import usage_summary


def replay(folder: Path, profile: str) -> dict[str, Any]:
    try:
        rows = _sklearnex(folder) if profile == "sklearnex" else _toolkit(folder)
        if not rows:
            raise ValueError("no eligible pilot sessions")
        return {"mode": "replay", "profile": profile, "observed_at": "2026-11-24T00:00:00+00:00",
                "repeats": 3, "sessions": rows,
                "usage": usage_summary(rows, 3), "pilot_usage": usage_summary(rows, 3, pilot=True)}
    except (OSError, ValueError, KeyError, TypeError, SyntaxError) as exc:
        raise InputError(f"cannot read the {profile} pilot archive ({type(exc).__name__})") from exc


def _sklearnex(folder: Path) -> list[dict[str, Any]]:
    r2 = folder / "axpilot" / "r2"
    archive = r2 / "scored2.json"
    tasks = _load(r2 / "tasks.json")
    cells: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in _load(archive):
        task = row["task"]
        if not isinstance(task, str):
            raise ValueError("invalid pilot task name")
        if task.startswith("skx-"):
            if not isinstance(row["run"], str):
                raise ValueError("invalid pilot repeat label")
            agent = "claude-code" if row["agent"] == "claude" else row["agent"]
            model = row.get("model", "pilot model")
            if not all(isinstance(value, str) and value for value in (agent, model, row["arm"])):
                raise ValueError("invalid pilot session identifier")
            cells[task, agent, model, row["arm"]].append(row)
    rows = [row for (task, _, _, _), group in cells.items() for row in _sklearnex_cell(group, tasks[task], archive)]
    return rows + _missing_sklearnex_rows(rows, tasks, archive)


def _missing_sklearnex_rows(rows: list[dict[str, Any]], tasks: dict[str, Any], archive: Path) -> list[dict[str, Any]]:
    eligible = {name: spec for name, spec in tasks.items() if name.startswith("skx-")}
    observed: dict[tuple[str, str, str], set[tuple[str, int]]] = defaultdict(set)
    for row in rows:
        observed[row["agent"], row["model"], row["arm"]].add((row["task"], row["repeat"]))
    missing: list[dict[str, Any]] = []
    for (agent, model, arm), present in observed.items():
        cell = {"agent": agent, "model": model, "arm": arm, "envfail": True}
        for name, spec in eligible.items():
            missing.extend(_row({**cell, "task": name, "run": rep - 1}, spec, archive, False)
                           for rep in range(1, 4) if (name, rep) not in present)
    return missing


def _sklearnex_cell(rows: list[dict[str, Any]], task: dict[str, Any], archive: Path) -> list[dict[str, Any]]:
    labels = [None if row["run"] == "command" else int(row["run"].removeprefix("run")) for row in rows]
    counts = Counter(label for label in labels if label is not None)
    if len(rows) > 3 or not counts.keys() <= {1, 2, 3}:
        raise ValueError("invalid pilot repeat index or count")
    unused = iter(sorted({1, 2, 3} - counts.keys()))
    seen: dict[int | None, list[dict[str, Any]]] = defaultdict(list)
    result = []
    for row, label in zip(rows, labels, strict=True):
        previous = seen[label]
        data = {key: value for key, value in row.items() if key != "run"}
        if data in previous:
            raise ValueError("duplicate pilot session")
        rep = label if label is not None and not previous else next(unused)
        previous.append(data)
        session = _sklearnex_row({**row, "run": rep - 1}, task, archive)
        if label is not None and counts[label] > 1:
            session.update(repeat_identity="ambiguous", archived_repeat=row["run"])
        result.append(session)
    return result


def _sklearnex_row(row: dict[str, Any], task: dict[str, Any], archive: Path) -> dict[str, Any]:
    result = _row(row, task, archive, row["ok_c"] and row["ok_i"])
    result.update(points=int(row["pts"]) if result["verdict"] != "INCONCLUSIVE" else None,
                  wall_s=row["wall"], cost_usd=row["cost"], tokens_in=row["tok"])
    return result


def _toolkit(folder: Path) -> list[dict[str, Any]]:
    tkm = folder / "tkm"
    tasks = _manifest(tkm / "tasks.py")
    rows = {}
    runs_dir = tkm / "runs"
    try:
        sources = children_holding(runs_dir, "*", "session.json")
    except OSError as exc:
        raise ValueError(unlistable_message(runs_dir, exc)) from exc
    for source in sources:
        data = _load(source)
        label = str(data["run"])
        if label not in {"0", "1", "2"}:
            continue
        model = data.get("model", "pilot model")
        if not isinstance(model, str) or not model:
            raise ValueError("invalid pilot session identifier")
        key = data["agent"], data["task"], int(label)
        if key in rows:
            raise ValueError("duplicate pilot session")
        passed = not (data.get("envfail") or data.get("env")) and data["check"]["correct"] and data["check"]["integrity"]
        result = _row(data, tasks[data["task"]], source, passed)
        transcript = source.with_name("transcript.jsonl")
        result.update(wall_s=data["wall_s"], tokens_in=data["tokens_in"], tokens_out=data["tokens_out"],
                      transcript=str(transcript) if transcript.is_file() else None)
        rows[key] = result
    models = {key[0]: r["model"] for key, r in rows.items()}
    for agent, model in models.items():
        for name, task in tasks.items():
            for rep in range(3):
                data = {"agent": agent, "model": model, "task": name, "run": rep, "envfail": True}
                rows.setdefault((agent, name, rep), _row(data, task, tkm / "tasks.py", False))
    return list(rows.values())


def _manifest(path: Path) -> dict[str, dict[str, Any]]:
    """Read the pilot's literal task names and group/card metadata without importing its code."""
    for stmt in ast.parse(path.read_text(encoding="utf-8-sig")).body:
        if not isinstance(stmt, ast.Assign) or not any(isinstance(n, ast.Name) and n.id == "T" for n in stmt.targets):
            continue
        if not isinstance(stmt.value, ast.Dict):
            break
        return {ast.literal_eval(key): _task_fields(value) for key, value in zip(stmt.value.keys, stmt.value.values, strict=True) if key}
    raise ValueError("missing pilot task manifest")


def _task_fields(node: ast.expr) -> dict[str, Any]:
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.func.id != "dict":
        raise ValueError("invalid pilot task metadata")
    return {kw.arg: ast.literal_eval(kw.value) for kw in node.keywords if kw.arg is not None and kw.arg in {"group", "card"}}


def _row(data: dict[str, Any], task: dict[str, Any], source: Path, passed: bool) -> dict[str, Any]:
    verdict = "INCONCLUSIVE" if data.get("envfail") or data.get("env") else "PASS" if passed else "FAIL"
    claimed = data.get("claimed") if verdict != "INCONCLUSIVE" else None
    return {"task": data["task"], "group": task["group"], "source": None, "component": task.get("card"),
            "agent": "claude-code" if data["agent"] == "claude" else data["agent"],
            "model": data.get("model", "pilot model"), "arm": data.get("arm", "base"),
            "repeat": int(data["run"]) + 1, "wall_s": None, "transcript": None,
            "record": str(source), "points": None, "cost_usd": None, "tokens_in": None, "tokens_out": None,
            "verdict": verdict, "claimed": claimed, "false_success": bool(claimed and verdict == "FAIL")}


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))
