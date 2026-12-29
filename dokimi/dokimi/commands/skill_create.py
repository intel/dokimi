# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Record the initial expert interview in the product skill brief."""

from __future__ import annotations

import argparse
import re
import shlex
import sys
from pathlib import Path

from dokimi import cli_output, markdown_blocks
from dokimi.atomic_write import write_text_atomic
from dokimi.commands.skill_init import create_workspace, validate_name
from dokimi.files import InputError

QUESTIONS = {
    "Intended users and recurring task": "What is one recent user request, in the user's words?",
    "Observable success and current failure": "What went wrong without a skill and how can you verify success?",
    "Product and owner": "Which product and owner can confirm the workflow?",
    "Supported versions, environments, and prerequisites": "Which versions and prerequisites matter?",
    "Boundary or failure": "What change to the input or state would require different advice?",
    "Out-of-scope work and stop conditions": "Which similar request should stay unaffected?",
    "Tool, workspace, publishing, and model-provider permissions": "What may the agent read, run, share or send?",
    "Sensitive inputs and approved substitutes": "What needs redaction and what can replace it?",
    "Evidence to verify": "Which approved sources and revisions can the agent check?",
    "Release blockers, target improvement, and acceptable cost": "What would justify shipping and at what cost?",
}


HANDOFF = (
    "Read AUTHORING.md and brief.md. Verify the task without a skill. Ask for owner confirmation of the "
    "Improvement target and scope before editing. Run skill status again. Fix a CLI, MCP tool, library or "
    "documentation issue at its source. Draft SKILL.md and evals.json only for a remaining workflow need. "
    "Ask before any paid calls."
)

_TARGET_LABEL = re.compile(
    r"^(?:[ \t]*(?:[-+*]|[0-9]+[.)])[ \t]+)?(?:\*{1,2}|_{1,2}|`)?"
    r"improvement[ \t]+target(?=[ \t]*(?::|\*|_|`|$))",
    re.IGNORECASE,
)


def improvement_target(lines: list[str]) -> str:
    """Return an empty target for undecided briefs. Legacy briefs keep the skill path."""
    blocks = markdown_blocks.read("\n".join(lines))
    excluded = markdown_blocks.fenced_lines(blocks.fences).union(*blocks.indented, *blocks.comments)
    prose = [line for index, line in enumerate(lines) if index not in excluded]
    prefix = "- Improvement target:"
    if any(_TARGET_LABEL.match(line) and not line.startswith(prefix) for line in prose):
        raise InputError("Use the exact field label '- Improvement target:' in the brief.")
    values = [line.removeprefix(prefix).strip().casefold() for line in prose if line.startswith(prefix)]
    if not values:
        return "" if any(line.rstrip() in {"## Product baseline", "### Product baseline"} for line in prose) else "skill"
    if values == [""]:
        return ""
    if len(values) != 1 or values[0] not in {"cli", "mcp", "library", "docs", "skill", "investigate"}:
        raise InputError("Use one Improvement target field with cli, mcp, library, docs, skill or investigate.")
    return values[0]


def register_create(skill_sub) -> None:
    """Add the offline interactive interview."""
    parser = skill_sub.add_parser(
        "create", help="Interview a product expert and save the answers in a skill workspace",
        description="Answer one question per line. Press Enter on a blank line to pause. No model calls.",
    )
    parser.add_argument("name", metavar="NAME", help="Lowercase skill name")
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--out-dir", type=Path, metavar="DIR", help="New workspace (default NAME-workspace)")
    where.add_argument("--resume-from", type=Path, metavar="FILE", help="Resume from the workspace brief.md")
    parser.add_argument("--json", action="store_true", help="Return the next question or the completed interview handoff")
    parser.add_argument("--answer-for", metavar="FIELD",
                        help="With --json and --resume-from, read one sanitized line from stdin through EOF "
                             "for the current data.field")
    parser.set_defaults(func=cmd_skill_create, emits_cli_output=True, cli_kind="skill create")


def _read(path: Path) -> str:
    if path.name != "brief.md" or path.is_symlink() or not path.is_file():
        raise InputError(f"Expected a regular workspace brief.md at {path}")
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise InputError(f"Cannot read {path}: {exc}") from exc


def interview_lines(text: str) -> list[str]:
    """Offer the two additional fields in older init briefs, persisting only on an answer."""
    lines = text.split("\n")
    additions = ("- Boundary or failure:", "- Evidence to verify:")
    anchor = "- Owner-confirmed scope and date:"
    if not any(line.startswith(additions) for line in lines):
        for index, line in enumerate(lines):
            if line.startswith(anchor):
                lines[index:index] = additions
                break
    return lines


def _missing_fields(path: Path, lines: list[str], name: str) -> dict[str, int]:
    if f"# Product skill brief for {name}" not in lines:
        raise InputError(f"{path} is not the brief for {name}. Check the workspace and name.")
    indices = {}
    for field in QUESTIONS:
        matches = [i for i, line in enumerate(lines) if line.startswith(f"- {field}:")]
        if len(matches) != 1:
            raise InputError(f"Expected one '{field}' field in {path}. Continue editing the brief by hand.")
        index = matches[0]
        if lines[index].rstrip() == f"- {field}:":
            indices[field] = index
    return indices


def _agent_answer() -> str:
    if sys.stdin is None:
        raise InputError("No stdin for --answer-for. Pipe one sanitized line.")
    try:
        lines = sys.stdin.read().splitlines()  # lines-ok: rejects line breaks in a stdin answer
    except (OSError, ValueError) as exc:
        raise InputError("Cannot read stdin for --answer-for. Pipe one sanitized line.") from exc
    if len(lines) != 1 or not lines[0].strip():
        raise InputError("--answer-for requires exactly one nonblank line on stdin.")
    return lines[0].strip()


def _save(path: Path, previous: str, lines: list[str], index: int, answer: str) -> str:
    lines[index] = f"{lines[index].rstrip()} {answer}"
    text = "\n".join(lines)
    lock = path.with_name(".brief.md.lock")
    try:
        lock.mkdir()
    except FileExistsError as exc:
        raise InputError(f"Another interview is saving. Retry after it finishes. Check {lock} if interrupted.") from exc
    except OSError as exc:
        raise InputError(f"Cannot lock {path}: {exc}") from exc
    try:
        if _read(path) != previous:
            raise InputError(f"{path} changed during the interview. Review the edits before resuming.")
        write_text_atomic(path, text)
    except (OSError, UnicodeError) as exc:
        raise InputError(f"Cannot save {path}: {exc}") from exc
    finally:
        try:
            lock.rmdir()
        except OSError as exc:
            raise InputError(f"Check the saved answers and remove the interview lock at {lock}: {exc}") from exc
    return text


def _emit_next(name: str, path: Path, missing: dict[str, int]) -> None:
    field = next(iter(missing), None)
    data = {
        "skill_name": name, "remaining": len(missing),
        "field": field, "question": QUESTIONS[field] if field else None,
    }
    if field is None:
        data["agent_prompt"] = HANDOFF
    cli_output.emit_leaf("skill create", data, artifacts={"brief": str(path)})


def cmd_skill_create(args: argparse.Namespace) -> None:
    """Save one answer at a time and leave evidence review to the author and their agent."""
    if args.answer_for is not None and not (args.json and args.resume_from):
        raise InputError("--answer-for requires --json and --resume-from. Start with skill create NAME --json.")
    if args.resume_from:
        validate_name(args.name)
        path = args.resume_from
    else:
        workspace = args.out_dir or Path(f"{args.name}-workspace")
        try:
            path = create_workspace(args.name, workspace)["brief.md"]
        except InputError as error:
            brief = workspace / "brief.md"
            if not isinstance(error.__cause__, FileExistsError) or not brief.is_file():
                raise
            if str(brief).startswith("-"):
                brief = brief.absolute()
            resume = render_command([
                "dokimi", "skill", "create", args.name, "--resume-from", str(brief),
                *(["--json"] if args.json else []),
            ])
            raise InputError(f"Workspace {workspace} already exists. Resume with {resume}.") from error
    if str(path).startswith("-"):
        path = path.absolute()
    previous = _read(path)
    lines = interview_lines(previous)
    missing = _missing_fields(path, lines, args.name)
    if args.answer_for is not None:
        if args.answer_for != next(iter(missing), None):
            raise InputError("Expected the current data.field. Resume with --json and omit --answer-for to refresh it.")
        _save(path, previous, lines, missing[args.answer_for], _agent_answer())
        del missing[args.answer_for]
    if args.json:
        _emit_next(args.name, path, missing)
        return
    _interview(args.name, path, previous, lines, missing)


def render_command(argv: list[str]) -> str:
    """Quote CLI suggestions for Windows PowerShell or a POSIX terminal."""
    if sys.platform == "win32":
        # PowerShell also treats smart single quotes as string delimiters.
        escapes = str.maketrans({quote: quote * 2 for quote in "'‘’‚‛"})
        return " ".join(
            word if re.fullmatch(r"[A-Za-z0-9_./:\\-]+", word) else "'" + word.translate(escapes) + "'"
            for word in argv
        )
    return shlex.join(argv)


def _interview(name: str, path: Path, previous: str, lines: list[str], missing: dict[str, int]) -> None:
    print(f"Saving local notes to {path}. Use sanitized examples. Leave a line blank to pause.")
    for field, index in missing.items():
        try:
            answer = input(QUESTIONS[field] + " ").strip()
        except EOFError:
            answer = ""
        except (OSError, UnicodeError) as exc:
            raise InputError(f"Cannot read an interview answer. Resume from {path} or use --json. {exc}") from exc
        if not answer:
            command = render_command(["dokimi", "skill", "create", name, "--resume-from", str(path)])
            print(f"Paused. Resume with {command}")
            return
        if "\r" in answer or "\n" in answer:
            raise InputError(f"Keep each answer on one line. Resume from {path} and retry this question.")
        previous = _save(path, previous, lines, index, answer)
    print(f"Open {path.parent} in your coding agent and give it this request.")
    print(HANDOFF)
