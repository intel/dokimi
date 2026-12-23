# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run free AI-Ready release checks."""

from __future__ import annotations

import os
import sys
from argparse import Namespace
from pathlib import Path

from dokimi import cli_flags, cli_output
from dokimi.artifacts import _write_target, load_artifact, save_artifact, stamp
from dokimi.atomic_write import publishes_by_rename, tmp_sibling
from dokimi.commands._output import exit_on_unwritable, protect_inputs
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE
from dokimi.files import InputError


def _prepare_output(out: Path) -> None:
    """Probe the artifact writer's destination before running any checks."""
    out.parent.mkdir(parents=True, exist_ok=True)
    target = _write_target(out)
    if target.is_dir():
        raise IsADirectoryError("output is a directory")
    if publishes_by_rename(target, replace_read_only=True):
        probe = tmp_sibling(target)
        with probe.open("xb"):
            pass
        probe.unlink()
    elif not os.access(target, os.W_OK):
        raise PermissionError("output is not writable")


def _evidence_inputs(spec: dict, spec_path: Path, base: Path) -> list[Path]:
    from dokimi.scorecard.release_sources import EvidenceError, declared_sources, source_url

    inputs = [spec_path]
    for field, target in declared_sources(spec):
        try:
            if not source_url(target):
                inputs.append(base / target)
        except EvidenceError as exc:
            raise InputError(f"{spec_path}: {field}: {exc}") from None
    return inputs


def _check(args: Namespace) -> None:
    from dokimi.scorecard.release import checks, require_package_readmes

    spec = load_artifact("release_check_spec", args.spec)
    require_package_readmes(spec)
    base = args.spec.resolve().parent
    inputs = _evidence_inputs(spec, args.spec, base)
    if args.out:
        try:
            protect_inputs(args.out, inputs, "release check")
            _prepare_output(args.out)
        except (OSError, ValueError) as exc:
            raise InputError(f"cannot write {args.out}: {exc}") from None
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
        _print_rows(data["items"])
    if "FAIL" in statuses:
        sys.exit(EXIT_FAILURE)
    if "INCONCLUSIVE" in statuses:
        sys.exit(EXIT_INCONCLUSIVE)


def _print_rows(items: list[dict]) -> None:
    """One line per row; under it each page check that did not pass, then the kept end of a failed run's output."""
    for row in items:
        reason = f" ({row['reason']})" if "reason" in row else ""
        print(f"{row['action']} {row['status']} {row['item']}{reason}")
        for check in row.get("checks", []):
            if check["status"] != "PASS":
                where = "".join(f", {label}{check[key]}" for key, label in (("location", "at "), ("http_status", "HTTP "))
                                if key in check)
                print(f"  {check['check']} {check['status']} ({check['reason']}{where})")
        for line in row.get("log_tail", "").splitlines():
            print(f"  | {line}")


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
