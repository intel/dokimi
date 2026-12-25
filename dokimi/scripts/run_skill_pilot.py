# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Plan or run the paired skill pilot in docs/evaluating-treatments.md."""

from __future__ import annotations

import argparse
import sys

from dokimi.cli import parse_args
from dokimi.commands.skill_pilot import add_pilot_flags, cmd_skill_pilot
from dokimi.console import tolerate_console_encoding
from dokimi.files import InputError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    add_pilot_flags(parser)
    parser.set_defaults(json=False, parse_command=parse_args, legacy_refusal=True)
    args = parser.parse_args(argv)
    if args.execute and args.max_usd is None:
        parser.error("--execute requires --max-usd for the preflight estimate")
    tolerate_console_encoding()
    try:
        cmd_skill_pilot(args)
    except InputError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
