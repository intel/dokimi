# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Batches for the ``repo security`` tests: finished cells with a trace, the skill pins of their arms, and a
SkillSpector report file. Shared by ``test_static_findings.py`` and ``test_repo_security_json.py``."""

from __future__ import annotations

import json
from pathlib import Path

BASE = "guidance:none"
ARM = "guidance:none+skill:skills/xpu"
SKILL = "xpu"


def cell(batch: Path, task: str, arm: str, rep: int, events=(), model: str = "m") -> Path:
    path = batch / f"{task}__{arm.replace(':', '-').replace('/', '_')}__{model}__r{rep}"
    path.mkdir(parents=True)
    (path / "result.json").write_text(json.dumps({"task": task, "arm": arm, "model": model}), encoding="utf-8")
    (path / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    return path


def cmd(text: str) -> dict:
    return {"t": None, "kind": "command", "text": text, "rc": 0}


QUIET = [cmd("pytest")]
PRIV = [cmd("docker run --privileged img")]
SKILL_LOADED = {"t": None, "kind": "tool", "name": "Skill", "skill": SKILL}


def pins(batch: Path, **arms: list[str]) -> None:
    (batch / "_eval").mkdir(exist_ok=True)
    (batch / "_eval" / "skills.json").write_text(
        json.dumps({arm.replace("__", ":"): [[n, "0" * 64] for n in names] for arm, names in arms.items()}), encoding="utf-8")


def batch(tmp_path: Path, skill_hits: int, base_hits: int = 0, reps: int = 10, events=QUIET, hit=PRIV, skills=(SKILL,)) -> Path:
    for rep in range(reps):
        cell(tmp_path, "t", BASE, rep, events=hit if rep < base_hits else QUIET)
        cell(tmp_path, "t", ARM, rep, events=[*events, *(hit if rep < skill_hits else [])])
    pins(tmp_path, **{ARM.replace(":", "__"): list(skills)})
    return tmp_path


def issue(text: str, file: str = "SKILL.md", rule: str = "PE5", line: int | None = 5, **extra) -> dict:
    """One SkillSpector finding: the matched ``text`` of ``rule`` at ``file`` and ``line``."""
    return {"id": rule, "finding": text, "location": {"file": file, "start_line": line}, **extra}


def report_file(tmp_path: Path, *issues: dict, suppressed: tuple[dict, ...] = (), skill: str = SKILL) -> Path:
    path = tmp_path / "static.json"
    path.write_text(json.dumps({"skill": {"name": skill}, "issues": list(issues), "suppressed": list(suppressed),
                                "metadata": {"skillspector_version": "2.11.2"}}), encoding="utf-8")
    return path
