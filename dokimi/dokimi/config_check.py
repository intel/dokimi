# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Check the product and intent registries for drift.

Usage:
    python -m dokimi.config_check
    python -m dokimi.config_check --tasks-root <dir> --questions-root <dir>

Exits 2 (an input error, with the message on stderr) when ``--tasks-root`` cannot be listed. Exits 1 if ``config/products.yaml`` and ``products.yaml`` disagree on
the GitHub repo of any shared product, or if ``intents.yaml`` references a
product key that is not registered in ``products.yaml``, or if a product's
coverage declaration is broken (``coverage_status: covered`` with no
resolvable task/question set, or a declared questions file that is absent).

The coverage half is checked against ``--tasks-root`` (task dirs with a
``task.toml`` or ``task.md``) and ``--questions-root`` (``<product_key>_golden.json`` files)
when they are given — those roots hold evaluation content and live outside this
repository. Without them the coverage check is limited to declaration validity.
Intended for CI.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dokimi.config import detect_registry_drift
from dokimi.console import tolerate_console_encoding
from dokimi.coverage import add_roots_args, coverage_issues
from dokimi.exit_codes import EXIT_FAILURE, EXIT_USAGE
from dokimi.files import InputError
from dokimi.intents import IntentRegistry


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m dokimi.config_check",
        description="Check the product and intent registries for drift.",
    )
    add_roots_args(
        parser,
        tasks_help="Directory of executable task dirs (each with task.toml or task.md) used to "
                   "resolve the work half of the coverage contract, e.g. "
                   "/path/to/content-repo/evaluation/harbor/tasks",
        questions_help="Directory holding <product_key>_golden.json question sets used to "
                       "resolve the awareness half, e.g. /path/to/content-repo/questions",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    tolerate_console_encoding()
    args = _parse_args(argv or [])
    issues = detect_registry_drift()
    issues += IntentRegistry().validate()
    try:
        issues += coverage_issues(
            tasks_dir=Path(args.tasks_root) if args.tasks_root else None,
            questions_dir=Path(args.questions_root) if args.questions_root else None,
        )
    except InputError as exc:  # a --tasks-root that cannot be listed: not a registry drift
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if issues:
        print("✗ registry drift detected:", file=sys.stderr)
        for issue in issues:
            print(f"  - {issue}", file=sys.stderr)
        return EXIT_FAILURE
    print("✓ product and intent registries are consistent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
