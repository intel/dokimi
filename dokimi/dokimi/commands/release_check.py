# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run free AI-Ready release checks."""

from __future__ import annotations

import sys
from collections.abc import Iterable
from argparse import Namespace
from pathlib import Path

from dokimi import cli_flags, cli_output
from dokimi.artifacts import load_artifact, save_artifact, stamp
from dokimi.commands._output import exit_on_unwritable
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE
from dokimi.utils import InputError


def _same_file(left: Path, right: Path) -> bool:
    if left.resolve() == right.resolve():
        return True
    try:
        return left.samefile(right)
    except OSError:
        return False


def _protect_inputs(out: Path, inputs: Iterable[Path]) -> None:
    rejected = out.with_name(out.name + ".rejected")
    for source in inputs:
        for target in (out, rejected):
            if _same_file(target, source):
                raise InputError(f"--out would overwrite or remove release check input {source} via {target}")


def _check(args: Namespace) -> None:
    from dokimi.scorecard.release import checks
    from dokimi.scorecard.release_sources import EvidenceError, declared_sources, source_url

    spec = load_artifact("release_check_spec", args.spec)
    base = args.spec.resolve().parent
    inputs = [args.spec]
    for field, target in declared_sources(spec):
        try:
            if not source_url(target):
                inputs.append(base / target)
        except EvidenceError as exc:
            raise InputError(f"{args.spec}: {field}: {exc}") from None
    if args.out:
        _protect_inputs(args.out, inputs)
    evidence = checks(spec, base)
    if args.out:
        with exit_on_unwritable(args.out):
            data = save_artifact("release_check", evidence, args.out)
    else:
        data = stamp("release_check", evidence)
    statuses = set(data["actions"].values())
    if args.json:
        cli_output.emit_leaf("release check", data, status="partial" if "INCONCLUSIVE" in statuses else "complete",
                             verdict="fail" if "FAIL" in statuses else None if "INCONCLUSIVE" in statuses else "pass")
    else:
        for row in data["items"]:
            reason = f" ({row['reason']})" if "reason" in row else ""
            print(f"{row['action']} {row['status']} {row['item']}{reason}")
    if "FAIL" in statuses:
        sys.exit(EXIT_FAILURE)
    if "INCONCLUSIVE" in statuses:
        sys.exit(EXIT_INCONCLUSIVE)


def register(sub) -> None:
    parent = sub.add_parser("release", help="Verify product delivery for AI-Ready releases")
    leaves = parent.add_subparsers(dest="release_cmd", required=True)
    p = leaves.add_parser("check", help="Run free AI-Ready Level 1 checks",
                          description="[free] Exit 0 on all passes, 1 on a failed check, "
                                      "2 for invalid input, and 3 on inconclusive checks without a failure.")
    p.add_argument("spec", type=Path, help="release_check_spec.v1 JSON for one delivery profile")
    cli_flags.add(p, "output", "--out", type=Path, help="Write a release_check.v1 record")
    cli_flags.add(p, "output", "--json", action="store_true", help="Print cli_output.v1 on stdout")
    p.set_defaults(func=_check, emits_cli_output=True, cli_kind="release check")
