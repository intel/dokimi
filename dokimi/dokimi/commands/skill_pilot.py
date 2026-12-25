# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Plan or run the paired skill pilot in docs/evaluating-treatments.md."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

from dokimi import cli_flags
from dokimi.cli_types import positive_int, positive_usd

KIND = "skill pilot"


def register_pilot(skill_sub, parse_command: Callable[[list[str]], argparse.Namespace]) -> None:
    """Add the paired skill pilot to the skill commands."""
    parser = skill_sub.add_parser("pilot", description=__doc__, help="Plan or run a paired skill pilot",
                                  allow_abbrev=False)
    add_pilot_flags(parser)
    cli_flags.add(parser, "output", "--json", action="store_true", help="Print cli_output.v1 on stdout")
    parser.set_defaults(func=cmd_skill_pilot, parse_command=parse_command, emits_cli_output=True,
                        legacy_refusal=False)


def add_pilot_flags(parser: argparse.ArgumentParser) -> None:
    """Share the pilot's inputs with the source-checkout script."""
    parser.set_defaults(cli_kind=KIND)
    parser.add_argument("--skill", required=True, type=Path, help="Skill directory containing SKILL.md")
    cli_flags.add(parser, "inputs", "--questions", required=True, type=Path, metavar="FILE",
                  help="Questions JSON from dokimi eval import")
    cli_flags.add(parser, "model", "--model", required=True, metavar="PROVIDER/MODEL",
                  help="Model for both answers")
    cli_flags.add(parser, "role_models", "--judge", required=True, metavar="PROVIDER/MODEL",
                  help="Model for imported expectations")
    cli_flags.add(parser, "output", "--out-dir", required=True, type=Path, metavar="DIR",
                  help="New directory for the pilot and its evidence")
    cli_flags.add(parser, "tokens", "--max-output-tokens", type=positive_int, default=1024, metavar="N",
                  help="Output token limit per answer (default 1024)")
    cli_flags.add(parser, "spend", "--max-usd", type=positive_usd, metavar="X",
                  help="Maximum preflight estimate in USD")
    parser.add_argument("--execute", action="store_true", help="Make paid model calls (requires --max-usd)")


def cmd_skill_pilot(args: argparse.Namespace) -> None:
    from dokimi.commands.skill_pilot_run import run_pilot

    run_pilot(args)
