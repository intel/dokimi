# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Measure the verifier effect of removing a rule and a matched control."""

from __future__ import annotations

import hashlib
import shutil
from collections import defaultdict
from pathlib import Path
from statistics import mean
from typing import Any

from .runner import is_errored
from .skill_treatment import check_skill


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
    if lines and lines[0].decode("utf-8-sig").startswith("---"):
        return next((i + 1 for i, line in enumerate(lines[1:], 2) if line.strip() == b"---"), 1)
    return 1


def prepare_ablation(
    skill: Path, output_dir: Path, *, claim_id: str, category: str,
    target_lines: str, control_lines: str, source: str = "SKILL.md",
) -> dict[str, Any]:
    """Copy three variants, keeping the plugin identity and all unrelated bytes fixed.

    The matched control is chosen by the author, who can judge its relevance.
    Line numbers are 1-based and inclusive, as shown by source editors.
    """
    skill = skill.resolve()
    if skill.is_file() and skill.name == "SKILL.md":
        skill = skill.parent
    name = check_skill(skill)
    if not claim_id.strip():
        raise ValueError("claim id cannot be empty")
    if output_dir.resolve().is_relative_to(skill):
        raise ValueError("choose an output directory outside the source skill")
    path = _source_path(source)
    raw = (skill / path).read_bytes()
    lines = raw.splitlines(keepends=True)
    body = _body_start(lines)
    target = _range(target_lines, lines, body)
    control = _range(control_lines, lines, body)
    if target.start < control.stop and control.start < target.stop:
        raise ValueError("target and control ranges overlap")
    output_dir.mkdir(parents=True, exist_ok=False)
    arms = {"no_skill": "docker-claude"}
    # Mirror plugin delivery. The skill checker has already validated internal links.
    def ignore(directory: str, entries: list[str]) -> list[str]:
        return ["evals"] if Path(directory) == skill else []

    for role, cut in (("full", range(0)), ("minus_claim", target), ("minus_control", control)):
        dest = output_dir / "variants" / role / skill.name
        shutil.copytree(str(skill), dest, ignore=ignore)
        if cut:
            (dest / path).write_bytes(b"".join(lines[:cut.start] + lines[cut.stop:]))
        if check_skill(dest) != name:
            raise ValueError("deletion changed skill identity")
        arms[role] = f"docker-claude-skill:{dest}"
    return {
        "claim_id": claim_id, "category": category, "source": path.as_posix(),
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "target_lines": target_lines, "control_lines": control_lines,
        "target_bytes": sum(len(lines[i]) for i in target),
        "control_bytes": sum(len(lines[i]) for i in control),
        "arms": arms,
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
