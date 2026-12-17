# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Command for auditing reviewed skill claims across ecosystem versions."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dokimi import cli_flags, cli_output
from dokimi.artifacts import load_artifact, save_artifact, stamp
from dokimi.commands._output import check_artifact_output, exit_on_unwritable, protect_inputs
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE
from dokimi.files import InputError

_KIND = "skill_drift"
_LEAF = "skill drift"


def _print_report(data: dict) -> None:
    dependency = data["dependency"]
    dependent = dependency["total"] - dependency["general"]
    print(f"Reviewed {dependency['total']} claims, {dependent} ecosystem-dependent, "
          f"{dependency['unguarded']} unguarded. Baseline {data['baseline']}.")
    for name, target in data["targets"].items():
        counts = ", ".join(f"{count} {status.replace('_', ' ')}" for status, count in target["counts"].items())
        retention = target["retention"]
        print(f"{name} ({target['version']}, {target['environment']}) — {counts}. "
              f"{retention['supported']}/{retention['eligible']} eligible baseline claims confirmed.")
        for key, row in target["verdicts"].items():
            if row["status"] in {"contradicted", "unverified"}:
                claim = data["claims"][key]
                span = claim["span"]
                print(f"  {span['path']}:{span['start_line']} {row['status']} {key} — "
                      f"{claim['statement']} ({row['reason']})")


def _prepare_output(args: argparse.Namespace, inputs: list[Path]) -> None:
    if args.out_dir:
        if args.out_dir.exists() or args.out_dir.is_symlink():
            raise InputError(f"--out-dir must name a new directory: {args.out_dir}")
        if args.out and _outputs_overlap(args.out, args.out_dir):
            raise InputError("--out and --out-dir must use separate paths")
    if args.out:
        protect_inputs(args.out, inputs, "skill drift")
        check_artifact_output(str(args.out))


def _outputs_overlap(out: Path, snapshot: Path) -> bool:
    root = snapshot.resolve()
    audit_paths = (out.resolve(), out.with_name(out.name + ".rejected").resolve())
    return any(path.is_relative_to(root) or root.is_relative_to(path) for path in audit_paths)


def _collect(args: argparse.Namespace, spec: dict) -> dict:
    from dokimi.novelty.skill_drift import audit, input_paths
    from dokimi.novelty.skill_drift_sources import EvidenceReader

    try:
        root = args.skill.resolve()
        base = args.spec.resolve().parent
        paths, evidence = input_paths(spec, root, base, require_local=bool(args.out_dir and not args.online))
        _prepare_output(args, [args.spec, *paths.values(), *evidence])
    except InputError:
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        raise InputError(f"cannot prepare skill drift inputs or output: {exc}") from exc

    reader = EvidenceReader(base, online=args.online)
    data = audit(spec, root, paths, reader)
    if args.out_dir:
        with exit_on_unwritable(args.out_dir):
            reader.write_snapshot(args.out_dir, spec, data)
    return data


def _run(args: argparse.Namespace) -> None:
    spec = load_artifact("skill_drift_spec", args.spec)
    data = _collect(args, spec)
    if args.out:
        with exit_on_unwritable(args.out):
            data = save_artifact(_KIND, data, args.out)
    else:
        data = stamp(_KIND, data)
    failed = any(target["counts"]["contradicted"] for target in data["targets"].values())
    unknown = any(target["counts"]["unverified"] for target in data["targets"].values())
    if args.json:
        cli_output.emit_leaf(_LEAF, data, status="partial" if unknown else "complete",
                             verdict="fail" if failed else None if unknown else "pass")
    else:
        _print_report(data)
    if failed:
        sys.exit(EXIT_FAILURE)
    if unknown:
        sys.exit(EXIT_INCONCLUSIVE)


def register_drift(skill_sub) -> None:
    parser = skill_sub.add_parser("drift", help="Check skill claims across ecosystem versions",
                                  description="[free] Audit reviewed claims against pinned evidence snapshots.")
    parser.add_argument("spec", type=Path, help="skill_drift_spec.v1 JSON claim and target manifest")
    parser.add_argument("--skill", type=Path, required=True, help="Directory containing the skill files")
    parser.add_argument("--online", action="store_true", help="Fetch evidence at declared HTTP(S) URLs")
    cli_flags.add(parser, "output", "--out-dir", type=Path, help="Write a new directory for offline replay")
    cli_flags.add(parser, "output", "--out", type=Path, help="Write a skill_drift.v1 record")
    cli_flags.add(parser, "output", "--json", action="store_true", help="Print cli_output.v1 on stdout")
    parser.set_defaults(func=_run, emits_cli_output=True, cli_kind=_LEAF)
