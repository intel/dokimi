# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Commands for authoring, checking and evaluating skills."""

from __future__ import annotations

import argparse


def register(sub, positive_int, parse_command) -> None:
    """Add the `skill` subcommand group."""
    skill_p = sub.add_parser(
        "skill",
        help="Start or check a skill, measure when it is selected, or propose improvements",
    )
    skill_sub = skill_p.add_subparsers(dest="skill_cmd", required=True)
    register_check(skill_sub)
    from dokimi.commands.routing_parser import add_skill_routing, add_skill_sensitivity
    from dokimi.commands.skill_capture_help import register_capture_help
    from dokimi.commands.skill_create import register_create
    from dokimi.commands.skill_drift import register_drift
    from dokimi.commands.skill_init import register_init
    from dokimi.commands.skill_pilot import register_pilot
    from dokimi.commands.skill_propose import register_propose
    from dokimi.commands.skill_status import register_status

    register_capture_help(skill_sub)
    register_drift(skill_sub)
    register_init(skill_sub)
    register_create(skill_sub)
    register_status(skill_sub)
    register_pilot(skill_sub, parse_command)
    add_skill_routing(skill_sub, positive_int)
    add_skill_sensitivity(skill_sub, positive_int)
    register_propose(skill_sub, positive_int)


def cmd_skill_check(args: argparse.Namespace) -> None:
    """`skill check SKILL --root ROOT`: the `catalog check` of ROOT, reporting SKILL only (#94 M3)."""
    from dokimi.commands.catalog import cmd_catalog_scan

    cmd_catalog_scan(argparse.Namespace(
        root=args.root, kind="skills", strict=args.strict, format=args.format,
        tasks_subdir="evaluation/harbor/tasks", per_skill=False, skip_nested=False,
        jsonl=None, jobs=None, resume=False, online=False, ignore=None, fail_on=None, only=args.skill))


def register_check(skill_sub) -> None:
    """Add `skill check SKILL`: the same checks as `catalog check`, for one skill."""
    check_p = skill_sub.add_parser(
        "check", help="Check one skill under --root: the catalog check's findings for it (same rules)"
    )
    check_p.add_argument("skill", help="The skill's name in the catalog: its skills.yaml name (its directory if the manifest "
                              "omits it), or with no skills.yaml its SKILL.md frontmatter name. "
                              "A skill that fails to load may be named differently")
    check_p.add_argument("--root", required=True, help="Local checkout the skill is under")
    check_p.add_argument("--strict", action="store_true",
                         help="Exit 1 on a spec error of the skill as well as on one that does not load, "
                              "and on a skill that grants unrestricted Bash and has a pipe-to-shell or "
                              "permission-bypass-flag finding")
    check_p.add_argument("--format", choices=["text", "json"], default="text",
                         help="text: one line for the skill; json: the catalog check's row for it")
    check_p.set_defaults(func=cmd_skill_check)
