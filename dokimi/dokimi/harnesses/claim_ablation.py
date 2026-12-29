# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Measure the verifier effect of removing a rule and a matched control."""

from __future__ import annotations

import shutil
from collections import defaultdict
from pathlib import Path
from statistics import mean
from typing import Any

from dokimi.digest import bytes_hex, tree_digest

from .runner import TaskSuiteRunner, is_errored
from .skill_treatment import check_skill
from .task_identity import shared_task_digest
from .tasks import TaskSpec, _task_build_timeout, _task_verify_timeout, effective_solve_timeout


def _range(spec: str, lines: list[bytes], first_body_line: int) -> range:
    start, _, end = spec.partition(":")
    lo, hi = int(start), int(end or start)  # count-ok: parse 1-based CLI line ranges
    if not first_body_line <= lo <= hi <= len(lines):
        raise ValueError(f"expected a body line range within {first_body_line}..{len(lines)}: {spec}")
    if not b"".join(lines[lo - 1:hi]).strip():
        raise ValueError("a deletion must contain text")
    return range(lo - 1, hi)


def _source_path(source: str) -> Path:
    path = Path(source)
    if (path.is_absolute() or ".." in path.parts or path.suffix.lower() != ".md"
            or path.parts[0] == "evals"):
        raise ValueError("source must be a Markdown file inside the delivered skill")
    return path


def _body_start(lines: list[bytes]) -> int:
    if lines and lines[0].decode("utf-8-sig").rstrip() == "---":
        return next((i + 1 for i, line in enumerate(lines[1:], 2) if line.strip() == b"---"), 1)
    return 1


def _copy_variant(skill: Path, dest: Path, source: Path, replacement: bytes | None) -> None:
    def ignore(directory: str, entries: list[str]) -> list[str]:
        return ["evals"] if Path(directory) == skill else []

    def copy_file(src: str, dst: str) -> str:
        # Delivery follows links. Remove the passage from every copy of the same source file.
        if replacement is not None and Path(src).samefile(source):
            Path(dst).write_bytes(replacement)
            shutil.copystat(src, dst)
            return dst
        return shutil.copy2(src, dst)

    shutil.copytree(str(skill), dest, ignore=ignore, copy_function=copy_file)


def prepare_ablation(
    skill: Path, output_dir: Path, *, claim_id: str, category: str | None,
    target_lines: str, control_lines: str, source: str = "SKILL.md",
    probe_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Copy three variants, keeping the plugin identity and all unrelated bytes fixed.

    The matched control is chosen by the author, who can judge its relevance.
    Line numbers are 1-based and inclusive, as shown by source editors.
    """
    if skill.name == "SKILL.md" and skill.is_file():
        skill = skill.parent
    skill = skill.resolve()
    name = check_skill(skill)
    if not claim_id.strip():
        raise ValueError("claim id cannot be empty")
    if output_dir.resolve().is_relative_to(skill):
        raise ValueError("choose an output directory outside the source skill")
    path = _source_path(source)
    source_file = (skill / path).resolve()
    raw = source_file.read_bytes()
    lines = raw.splitlines(keepends=True)
    body = _body_start(lines)
    target = _range(target_lines, lines, body)
    control = _range(control_lines, lines, body)
    if target.start < control.stop and control.start < target.stop:
        raise ValueError("target and control ranges overlap")
    source_sha256 = bytes_hex(raw)
    target_text = b"".join(lines[target.start:target.stop])
    target_sha256 = bytes_hex(target_text)
    category = _bound_category(category, probe_evidence, path, source_sha256, target_sha256)
    output_dir.mkdir(parents=True, exist_ok=False)
    arms = {"no_skill": "docker-claude"}
    variants = {}
    for role, cut in (("full", range(0)), ("minus_claim", target), ("minus_control", control)):
        dest = output_dir / "variants" / role / skill.name
        replacement = b"".join(lines[:cut.start] + lines[cut.stop:]) if cut else None
        _copy_variant(skill, dest, source_file, replacement)
        if check_skill(dest) != name:
            raise ValueError("deletion changed skill identity")
        arms[role] = f"docker-claude-skill:{dest}"
        variants[role] = {
            "directory": dest.relative_to(output_dir).as_posix(),
            "tree_sha256": tree_digest(dest, tracked={}),
            "source_sha256": bytes_hex((dest / path).read_bytes()),
        }
    control_text = b"".join(lines[control.start:control.stop])
    return {
        "claim_id": claim_id, "category": category, "source": path.as_posix(),
        "source_sha256": source_sha256,
        "target_lines": target_lines, "control_lines": control_lines,
        "target_bytes": len(target_text), "control_bytes": len(control_text),
        "arms": arms,
        **({"probe_evidence": probe_evidence} if probe_evidence is not None else {}),
        "manifest": {
            "target_sha256": target_sha256, "control_sha256": bytes_hex(control_text),
            "variants": variants,
        },
    }


def _bound_category(
    declared: str | None, evidence: dict[str, Any] | None, path: Path, source_sha256: str, target_sha256: str,
) -> str:
    if evidence is None:
        return declared or "unmeasured"
    expected = {"source": path.as_posix(), "source_sha256": source_sha256, "target_sha256": target_sha256}
    for key, value in expected.items():
        if evidence["artifact"][key] != value:
            raise ValueError(f"--probe-evidence: {key} does not match the deletion's source or target bytes")
    return declared or evidence["category"]


def complete_manifest(study: dict[str, Any], runner: TaskSuiteRunner) -> None:
    """Record the plan before the first solver starts, without host paths in the manifest."""
    roles = {harness: role for role, harness in study["arms"].items()}
    tasks = {task.name: _task_manifest(task) for task in runner.tasks}
    for task, harness, repeat in runner.planned_cells():
        tasks[task.name]["order"].append({"arm": roles[harness], "repeat": repeat})
    study["manifest"].update(
        tasks=tasks, model=runner.model, dry_run=runner.dry_run, network=list(runner.network),
        order_seed=runner.order_seed, max_budget_usd=runner.max_budget_usd,
    )


def _task_manifest(task: TaskSpec) -> dict[str, Any]:
    shared_digest = shared_task_digest(task)
    return {
        "task_sha256": shared_digest,
        "verifier_sha256": tree_digest(task.tests_dir, tracked={}) if shared_digest and task.tests_dir.is_dir() else None,
        "docker_image": task.docker_image,
        "solve_timeout_sec": effective_solve_timeout(task),
        "verify_timeout_sec": _task_verify_timeout(task),
        "build_timeout_sec": _task_build_timeout(task),
        "order": [],
    }


def paired_effects(data: dict[str, Any]) -> dict[str, Any]:
    """Use identical complete blocks for all contrasts and weight each task equally."""
    arms = data["claim_ablation"]["arms"]
    roles = {h: role for role, h in arms.items()}
    tasks = [task["name"] for task in data["tasks"]]
    repeats = data.get("repeats", 1)
    blocks: dict[tuple[str, int], dict[str, bool]] = defaultdict(dict)
    for row in data["results"]:
        if is_errored(row) or row["metrics"].get("dry_run"):
            continue
        block = blocks[row["task"], row.get("repeat", 1)]
        role = roles[row["harness"]]
        if role in block:
            raise ValueError("duplicate task, repeat and arm")
        block[role] = row["passed"] is True

    rates: list[dict[str, float]] = []
    complete = 0
    for task in tasks:
        scored = [blocks[task, r] for r in range(1, repeats + 1)
                  if len(blocks[task, r]) == len(arms)]
        if scored:
            complete += len(scored)
            rates.append({role: mean(block[role] for block in scored) for role in arms})
    return {
        "complete": complete, "planned": len(tasks) * repeats, "tasks": len(rates),
        "rates": {role: mean(row[role] for row in rates) for role in arms} if rates else {},
    }
