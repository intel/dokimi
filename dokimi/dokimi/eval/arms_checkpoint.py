# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Compatibility checks and record recovery for interrupted local-skill arms runs."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dokimi._version import __version__
from dokimi.artifacts import ArtifactValidationError, validate_artifact
from dokimi.caching import is_empty_reply
from dokimi.digest import digest_text, tree_digest
from dokimi.dokimi_commit import dokimi_commit
from dokimi.eval.judge_context import JudgeContextStore
from dokimi.eval.question_text import question_text_of
from dokimi.files import InputError, read_json_input
from dokimi.llm import resolve_model
from dokimi.plugins import PluginWrappedTreatment
from dokimi.records import Record, question_id, records as as_records
from dokimi.skills import Skill
from dokimi.treatments.arms import (
    AgentProfileTreatment,
    BaselineTreatment,
    CombinedTreatment,
    SkillAgentTreatment,
    SkillCatalogTreatment,
    SkillTreatment,
)
from dokimi.treatments.base import Treatment

_NON_ANSWER_SETTINGS = frozenset({
    "concurrency", "judge", "judge_model", "judge_provider", "judge_temperature", "judge_panel", "stats_correction",
})


def _skill_identity(skill: Skill) -> str:
    # Include untracked skill files and the loaded body. Git's metadata is outside the treatment.
    files = tree_digest(skill.path.parent.resolve(), exclude=(".git",), strict=True, tracked={})
    return digest_text(json.dumps([skill.name, skill.description, skill.body, files]))


def _arm_skills(treatment: Treatment) -> Iterator[Skill]:
    if isinstance(treatment, PluginWrappedTreatment):
        yield from _arm_skills(treatment.inner)
    elif isinstance(treatment, CombinedTreatment):
        for child in treatment.treatments:
            yield from _arm_skills(child)
    elif isinstance(treatment, SkillCatalogTreatment):
        yield from treatment.skills
    elif isinstance(treatment, (SkillAgentTreatment, SkillTreatment)):
        yield treatment.skill


def _refuse_skill_outputs(treatments: list[Treatment], outputs: tuple[tuple[str, Path], ...]) -> None:
    roots = {skill.path.parent.resolve() for treatment in treatments for skill in _arm_skills(treatment)}
    if not roots:
        return
    for flag, path in outputs:
        try:
            parent, target = path.parent.resolve(), path.resolve()
        except (OSError, RuntimeError) as exc:
            raise InputError(f"{flag} {path}: cannot resolve the output path: {exc}") from exc
        # A checkpoint is written beside --out, even if --out links elsewhere.
        for root in sorted(roots):
            if parent.is_relative_to(root) or target.is_relative_to(root):
                raise InputError(f"{flag} {path}: choose a path outside the skill directory {root}")


def _treatment_identity(treatment: Treatment) -> list[Any]:
    if isinstance(treatment, PluginWrappedTreatment):
        return [treatment.plugin_set, _treatment_identity(treatment.inner)]
    if isinstance(treatment, CombinedTreatment):
        return [treatment.name, [_treatment_identity(child) for child in treatment.treatments]]
    identity = [treatment.name, type(treatment).__name__]
    if isinstance(treatment, BaselineTreatment):
        return identity
    if isinstance(treatment, AgentProfileTreatment):
        return [*identity, treatment.max_chars, treatment.profile.system_prompt]
    if isinstance(treatment, (SkillAgentTreatment, SkillTreatment)):
        return [*identity, treatment.max_chars, _skill_identity(treatment.skill)]
    if isinstance(treatment, SkillCatalogTreatment):
        return [*identity, treatment.max_chars, [_skill_identity(skill) for skill in treatment.skills]]
    raise ValueError(f"arm {treatment.name!r} depends on input that cannot be fingerprinted")


def fingerprint(config: dict, treatments: list[Treatment], questions: list[dict]) -> str:
    """Hash the ordered inputs, Dokimi revision and settings needed to reuse answers and their material."""
    if config["session_turns"] is not None:
        raise ValueError("session runs cannot be resumed")
    settings = {key: value for key, value in config.items() if key not in _NON_ANSWER_SETTINGS}
    identities = [_treatment_identity(treatment) for treatment in treatments]
    settings["answer_route"] = resolve_model(settings["model"], settings["provider"])
    return digest_text(json.dumps(
        ["arms-resume.v1", __version__, dokimi_commit(), settings, identities, questions], sort_keys=True,
    ))


def read_checkpoint(path: Path) -> dict:
    data = read_json_input(path, flag="--resume-from")
    if not isinstance(data, dict) or data.get("schema_version") != "arms.v1" or "partial" not in data:
        raise InputError(f"--resume-from {path}: expected an arms.v1 checkpoint")
    try:
        validate_artifact("arms", data)
    except ArtifactValidationError as exc:
        raise InputError(f"--resume-from {path}: {exc}") from exc
    if not data["partial"].get("resume_fingerprint"):
        raise InputError(f"--resume-from {path}: this checkpoint has no resume fingerprint")
    return data


@dataclass
class RestoredAnswers:
    records: dict[int, dict]
    context: JudgeContextStore


def _is_complete(row: Record, arms: list[str]) -> bool:
    for arm in arms:
        cell = row.answer(arm)
        if cell is None or cell.raw.get("error") or is_empty_reply(cell.text):
            return False
    return set(row.answers) == set(arms)


def restore(data: dict, expected: str, questions: list[dict], arms: list[str],
            judge_context: str, path: Path) -> RestoredAnswers:
    """Seed completed questions by index, including any saved out of execution order."""
    label = f"--resume-from {path}"
    partial = data["partial"]
    if partial["resume_fingerprint"] != expected or data["arms"] != arms:
        raise InputError(f"{label}: questions, run settings or treatment contents differ from the checkpoint")
    rows = as_records(data["answers"], source=label, kind="answers")
    if partial["questions_requested"] != len(questions) or partial["questions_recorded"] != len(rows):
        raise InputError(f"{label}: inconsistent checkpoint question counts")
    indices = {question_id(question): index for index, question in enumerate(questions)}
    seen: set[int] = set()
    completed: dict[int, dict] = {}
    for row in rows:
        index = indices.get(row.question_id)
        if index is None or index in seen or row.question_text != question_text_of(questions[index]):
            raise InputError(f"{label}: unexpected or repeated answer record for question {row.question_id!r}")
        seen.add(index)
        if _is_complete(row, arms):
            completed[index] = dict(row.raw)
    store = JudgeContextStore.from_artifact({
        "arms": arms,
        "answers": list(completed.values()),
        "judge_context": data.get("judge_context"),
        "judge_materials": data.get("judge_materials"),
    })
    if store.mode != judge_context or any(
        store.get(question_id(questions[index]), arm) is None for index in completed for arm in arms
    ):
        raise InputError(f"{label}: the completed answers are missing matching judge context")
    return RestoredAnswers(completed, store)


def checkpoint_setup(config: dict, treatments: list[Treatment], questions: list[dict],
                     source: Path | None, *, outputs: tuple[tuple[str, Path], ...] = (),
                     ) -> tuple[str | None, RestoredAnswers | None]:
    if outputs:
        _refuse_skill_outputs(treatments, outputs)
    data = read_checkpoint(source) if source is not None else None
    try:
        identity = fingerprint(config, treatments, questions)
    except (OSError, ValueError, RecursionError) as exc:
        if source is not None:
            raise InputError(f"--resume-from {source}: cannot identify the run inputs: {exc}") from exc
        return None, None
    if source is None or data is None:
        return identity, None
    arms = [treatment.name for treatment in treatments]
    return identity, restore(data, identity, questions, arms, config["judge_context"], source)
