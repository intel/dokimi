# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Inspect a skill authoring workspace locally without changing it."""

from __future__ import annotations

import argparse
import os
import re
from dataclasses import dataclass, field
from datetime import date
from itertools import takewhile
from pathlib import Path
from typing import Any

import yaml

from dokimi import cli_output, records
from dokimi.artifacts import stamp, validate_artifact
from dokimi.commands.skill_create import QUESTIONS, _missing_fields, improvement_target, interview_lines, render_command
from dokimi.commands.skill_init import validate_name
from dokimi.commands.skill_pilot_run import _has_successful_grade
from dokimi.files import InputError
from dokimi.frontmatter import parse_frontmatter_strict
from dokimi.questions.artifact import load_questions
from dokimi.skills.formats import lint_agent_skill
from dokimi.task_formats.imports.skill_creator import import_file

_CONFIRMATION = "- Owner-confirmed scope and date:"
_DRAFT = "Replace the draft description and every instruction below"


@dataclass(frozen=True)
class Progress:
    stage: str
    next_step: str
    blockers: list[dict[str, str]] = field(default_factory=list)
    commands: list[list[str]] = field(default_factory=list)
    interview_field: str | None = None
    improvement_target: str | None = None


def register_status(skill_sub) -> None:
    """Add the offline workspace status command."""
    parser = skill_sub.add_parser("status", help="Show local authoring progress and the next step")
    parser.add_argument("name", metavar="NAME", help="Skill name used to create the workspace")
    parser.add_argument("--root", required=True, type=Path, metavar="WORKSPACE", help="Skill authoring workspace")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout")
    output.add_argument("--readiness", action="store_true",
                        help="Check the skill, evals and brief before paid evaluation (exit 1 on blockers)")
    parser.set_defaults(func=cmd_skill_status, emits_cli_output=True, cli_kind="skill status")


def _regular(path: Path, root: Path) -> bool:
    try:
        return path.is_file() and all(not entry.is_symlink() for entry in (path, *path.parents)
                                      if entry.is_relative_to(root) and entry != root)
    except OSError:
        return False


def _need(stage: str, code: str, message: str, action: str, *commands: list[str]) -> Progress:
    return Progress(stage, action, [{"code": code, "message": message}], list(commands))


def _confirmed(decision: str) -> bool:
    if re.match(r"(?:pending|unconfirmed|unknown|declined|not (?:approved|confirmed|yet)|tbd|tbc|todo|"
                r"awaiting|to be confirmed|n/a)\b|(?:no|none|[-?]+)\W*$", decision, re.I):
        return False
    for value in re.findall(r"\b[0-9]{4}-[0-9]{2}-[0-9]{2}\b", decision):
        try:
            date.fromisoformat(value)
        except ValueError:
            continue
        return True
    return False


def _product_step(target: str) -> Progress | None:
    if not target:
        return _need("choose_target", "target_missing", "brief.md needs an Improvement target.",
                     "Review the baseline without a skill with the owner. Set Improvement target to cli, mcp, "
                     "library, docs, skill or investigate in brief.md.")
    if target == "skill":
        return None
    if target == "investigate":
        return Progress("investigate", "Get a sanitized reproduction on the supported version without a skill. "
                        "Resolve conflicting evidence with the owner before choosing what to change.",
                        improvement_target=target)
    if target == "docs":
        return Progress("improve_docs", "Reproduce the published instructions in a clean environment. "
                        "Correct the example and recheck the same task without a skill. Use trusted inputs only.",
                        commands=[["dokimi", "release", "check", "--help"], ["dokimi", "recheck", "--help"]],
                        improvement_target=target)
    if target == "library":
        action = ("Check the library result and side effects with an independent verifier and controls. "
                  "Compare pinned versions on the same tasks without a skill. Ask before paid runs.")
        commands = [["dokimi", "eval", "check", "--help"], ["dokimi", "agent", "run", "--help"]]
    else:
        source = "CLI help" if target == "cli" else "MCP tools/list inventory"
        action = (f"Inspect the saved {source} with --{target}. Compare the original and one fix without a skill "
                  "on the same verified tasks, including an unrelated control.")
        commands = [["dokimi", "tools", "inspect", "--help"], ["dokimi", "tools", "compare", "--help"]]
    return Progress("improve_product", action + " Record results in brief.md. Stop if the fix resolves the need.",
                    commands=commands, improvement_target=target)


def _interview(path: Path, name: str, root: Path) -> Progress | None:
    try:
        if not _regular(path, root):
            raise InputError("brief must be a regular workspace file")
        lines = interview_lines(path.read_text(encoding="utf-8"))
        missing = _missing_fields(path, lines, name)
    except (OSError, UnicodeError, InputError):
        return _need("interview", "brief_invalid", "brief.md is missing, unreadable, or has unexpected fields.",
                     "Restore the workspace brief for this skill and retain any existing answers.")
    if missing:
        return Progress(
            "interview", "Resume the interview at the next unanswered field.",
            [{"code": "interview_field_missing", "message": key} for key in missing],
            [["dokimi", "skill", "create", name, "--resume-from", str(path), "--json"]],
            next(iter(missing)),
        )
    try:
        target = improvement_target(lines)
    except InputError as exc:
        return _need("confirm_scope", "invalid_target", str(exc), "Confirm the intended change with the owner.")
    positions = [index for index, line in enumerate(lines) if line.startswith(_CONFIRMATION)]
    decision = ""
    if len(positions) == 1:
        index = positions[0]
        continuation = takewhile(lambda line: line.startswith(("  ", "\t")) and line.strip(), lines[index + 1:])
        decision = " ".join([lines[index].removeprefix(_CONFIRMATION).strip(),
                             *(line.strip() for line in continuation)]).strip()
    if not _confirmed(decision):
        return _need("confirm_scope", "confirmation_missing", "brief.md needs one completed owner confirmation field.",
                     "Verify the task without a skill. Ask the owner to confirm the Improvement target and scope. "
                     "Record the date as YYYY-MM-DD.")
    return _product_step(target)


def _draft(path: Path, root: Path, check: list[str]) -> Progress | None:
    try:
        if not _regular(path, root):
            raise InputError("skill must be a regular workspace file")
        meta, body = parse_frontmatter_strict(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, InputError):
        return _need("draft_skill", "skill_missing", "SKILL.md is missing or unreadable.",
                     "Write SKILL.md with owner-confirmed, source-backed guidance.")
    except yaml.YAMLError:
        return _need("draft_skill", "skill_invalid", "SKILL.md has invalid YAML frontmatter.",
                     "Use the strict skill check to diagnose format problems and fix SKILL.md.", check)
    if str(meta.get("description", "")).startswith("DRAFT.") or _DRAFT in body:
        return _need("draft_skill", "skill_is_draft", "SKILL.md still contains scaffold text.",
                     "Replace the draft description and body with verified guidance.")
    if lint_agent_skill(meta, path) or not body.strip():
        return _need("draft_skill", "skill_invalid", "SKILL.md needs valid frontmatter and a body.",
                     "Use the strict skill check to diagnose format problems and fix SKILL.md.", check)
    return None


def _question_content(records: list[dict]) -> list[dict]:
    # The importer records its CLI path spelling, which can vary by working directory.
    return [{**record, "metadata": {k: v for k, v in record.get("metadata", {}).items() if k != "source_path"}}
            for record in records]


def _evals(path: Path, name: str, root: Path) -> tuple[str | None, list[dict]]:
    if not _regular(path, root):
        return "evals_missing", []
    try:
        imported = import_file(path)
        artifact = stamp("questions", imported.artifact())
        validate_artifact("questions", artifact)
    except (OSError, ValueError, RecursionError):
        return "evals_invalid", []
    if any(note.endswith(" skipped") for note in imported.lossy):
        return "evals_skipped_rows", []
    if not imported.questions:
        return "evals_empty", []
    if any(record.get("expected_skill") != name for record in imported.questions):
        return "evals_skill_mismatch", []
    return None, artifact["questions"]


def _questions(path: Path, root: Path, expected: list[dict]) -> str | None:
    if not _regular(path, root):
        return "questions_missing"
    try:
        actual = load_questions(path)
        if _question_content(actual.questions) != _question_content(expected):
            return "questions_stale"
    except (OSError, ValueError, RecursionError):
        return "questions_invalid"
    return None


def _scored(path: Path | None) -> bool:
    try:
        return path is not None and _has_successful_grade(records.load(path))
    except (OSError, ValueError, RecursionError):
        return False


_EVALS_MESSAGES = {
    "evals_missing": "evals.json is missing or unreadable.",
    "evals_invalid": "evals.json cannot be imported into a valid questions artifact. Check its format and unique IDs.",
    "evals_skipped_rows": "The importer would skip rows without prompts or grading criteria.",
    "evals_empty": "evals.json has no evaluation cases.",
    "evals_skill_mismatch": "Set skill_name in evals.json to the workspace skill name.",
}

_QUESTIONS_MESSAGES = {
    "questions_missing": "questions.json has not been imported or is unreadable.",
    "questions_invalid": "questions.json is not a valid imported questions artifact.",
    "questions_stale": "questions.json differs from a fresh import of evals.json.",
}


def _progress(name: str, root: Path, paths: dict[str, Path]) -> Progress:
    check = ["dokimi", "skill", "check", name, "--root", str(root), "--strict"]
    authoring = _interview(paths["brief"], name, root) or _draft(paths["skill"], root, check)
    if authoring is not None:
        return authoring
    problem, expected = _evals(paths["evals"], name, root)
    if problem is not None:
        return _need("author_evals", problem, _EVALS_MESSAGES[problem],
                     "Write or repair the development cases and their observable criteria in evals.json.")
    readiness = ["dokimi", "skill", "status", name, "--root", str(root), "--readiness"]
    problem = _questions(paths["questions"], root, expected)
    if problem is not None:
        if paths["questions"].is_symlink():
            return _need("import_questions", "questions_symlink", "questions.json is a symbolic link.",
                         "Move the link aside before importing into a regular workspace file.")
        return _need("import_questions", problem, _QUESTIONS_MESSAGES[problem],
                     "Check local readiness, import the current evals, then run the leak scan.", readiness,
                     ["dokimi", "eval", "import", str(paths["evals"]), "--out", str(paths["questions"])])
    leak = ["dokimi", "eval", "leak", str(paths["skill"].parent), str(paths["questions"])]
    if any(key.startswith("pilot") for key in paths):
        if not _scored(paths.get("pilot_reference")):
            return _need("local_checks", "pilot_unscored", "The saved pilot has no scored results.",
                         "Check local readiness, inspect the saved answers and run status, then use skill pilot "
                         "with a fresh output directory. Ask the owner to approve the inputs, models and budget "
                         "before executing it.",
                         readiness, check, leak, ["dokimi", "skill", "pilot", "--help"])
        return Progress("review_pilot", "Review the saved pilot alongside the current skill and questions. "
                        "Verify the tested revision and inspect paired answers, criteria, errors and cost. "
                        "Revisit the Improvement target if both arms expose a product failure. "
                        "Record the owner decision after independent validation.", commands=[check, leak])
    return Progress("local_checks", "Check local readiness, run the strict skill check and leak scan. Resolve findings, then use "
                    "skill pilot to plan a paired comparison. Ask the owner to approve the inputs, models and "
                    "budget before executing it.", commands=[readiness, check, leak, ["dokimi", "skill", "pilot", "--help"]])


def _workspace_paths(root: Path, name: str) -> dict[str, Path]:
    paths = {
        "authoring": root / "AUTHORING.md",
        "brief": root / "brief.md",
        "skill": root / "skills" / name / "SKILL.md",
        "evals": root / "evals.json",
        "questions": root / "questions.json",
    }
    for key, relative in (
        ("pilot_report", "results/pilot/pilot.md"),
        ("pilot", "results/pilot/arms/arms.v1.json"),
        ("pilot", "results/pilot/arms.v1.json"),
        ("pilot_reference", "results/pilot/reference-scored.arms.v1.json"),
        ("pilot_reference", "results/pilot-reference.json"),
    ):
        if key not in paths and _regular(root / relative, root):
            paths[key] = root / relative
    return paths


def _run_readiness(root: Path, name: str) -> None:
    from dokimi.commands.skill_readiness import run

    try:
        resolved = root.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise InputError(f"Cannot resolve workspace at {root}. Check --root. {exc}") from exc
    if result := run(resolved, name):
        raise SystemExit(result)


def cmd_skill_status(args: argparse.Namespace) -> None:
    """Report the earliest authoring step with a local blocker."""
    name, root = args.name, args.root
    validate_name(name)
    if str(root).startswith("-"):
        root = root.absolute()
    try:
        with os.scandir(root):
            pass
    except OSError as exc:
        raise InputError(f"Cannot open workspace at {root}. Check --root. {exc}") from exc
    if args.readiness:
        _run_readiness(root, name)
        return
    paths = _workspace_paths(root, name)
    progress = _progress(name, root, paths)
    artifacts = {key: str(path) for key, path in paths.items()}
    if args.json:
        data: dict[str, Any] = {"skill_name": name, "stage": progress.stage, "blockers": progress.blockers,
                "next_step": progress.next_step}
        if progress.improvement_target is not None:
            data["improvement_target"] = progress.improvement_target
        if progress.interview_field is not None:
            data.update(field=progress.interview_field, question=QUESTIONS[progress.interview_field])
        cli_output.emit_leaf("skill status", data, artifacts=artifacts,
                             next_steps=[cli_output.free_step(argv, progress.next_step) for argv in progress.commands])
        return
    print(f"{name} workspace stage — {progress.stage}")
    for blocker in progress.blockers:
        print(f"- {blocker['message']}")
    print(progress.next_step)
    for argv in progress.commands:
        print(render_command(argv))
    for key, path in artifacts.items():
        print(f"{key} — {path}")
