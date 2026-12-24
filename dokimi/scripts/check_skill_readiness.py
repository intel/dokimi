# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Source-checkout entry point for the skill readiness check."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dokimi.commands.skill_readiness import run  # noqa: E402 - use the source checkout
from dokimi.external.validate import NAME_MAX, NAME_PATTERN  # noqa: E402 - use the source checkout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check a product skill workspace before paid evaluation.")
    parser.add_argument("workspace", type=Path, help="workspace containing skills/, evals.json and brief.md")
    parser.add_argument("skill", help="skill name under skills/")
    args = parser.parse_args(argv)
    if len(args.skill) > NAME_MAX or not NAME_PATTERN.fullmatch(args.skill):
        parser.error(f"skill must be a lowercase kebab-case name of at most {NAME_MAX} characters")
    try:
        root = args.workspace.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        parser.error(f"cannot resolve workspace: {exc}")

    return run(root, args.skill)


if __name__ == "__main__":
    sys.exit(main())  # Exit status follows the readiness contract in docs/features/skills.md.
