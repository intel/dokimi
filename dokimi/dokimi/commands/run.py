# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""docs check and docs compare subcommands."""

from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from pathlib import Path

from dokimi import cli_flags
from dokimi.commands._output import exit_on_rejected
from dokimi.exit_codes import EXIT_FAILURE, EXIT_USAGE
from dokimi.metrics.example_runner import ExecutionRefused
from dokimi.report.json_report import write_json
from dokimi.report.markdown_report import write_compare_report, write_run_report
from dokimi.runner.compare import CompareInputError, compare_snapshots
from dokimi.runner.run import DocLoadError, load_benchmark_spec, run_benchmark, save_snapshot
from dokimi.runner.spec import DocSelectionError
from dokimi.files import InputError

logger = logging.getLogger(__name__)


def _run_or_exit(root: Path, spec_path: Path) -> dict:
    """Run the benchmark; a bad spec, an unreadable doc, a doc selection it refuses or
    example limits the host cannot apply exit 2.

    Exit 1 is the verdict code of --strict (see cmd_run).
    """
    try:
        load_benchmark_spec(spec_path)  # fail on a spec that cannot be read, parsed or validated, before the run
    except (RuntimeError, ValueError) as exc:
        raise InputError(f"{spec_path}: {exc}") from exc
    try:
        return run_benchmark(root, spec_path)
    except DocLoadError as exc:
        raise InputError(str(exc)) from exc
    except (DocSelectionError, ExecutionRefused) as exc:  # e.g. fewer docs than min_docs, a cap the host lacks
        raise InputError(str(exc)) from exc


def _write_outputs(writes) -> None:
    """Run each (writer, data, path); an unwritable path exits 2 naming it."""
    for writer, data, path in writes:
        try:
            writer(data, path)
        except OSError as exc:
            print(f"Error: cannot write {path}: {exc}", file=sys.stderr)
            sys.exit(EXIT_USAGE)


def _write_snapshot_and_report(result: dict, out_json: Path, out_md: Path) -> None:
    """Both files, whatever the other one does; the snapshot's failure decides the exit (1 refused, 2 unwritable).

    After a failed snapshot the report's own failure is only reported (:func:`_report_after_failed_snapshot`).
    """
    with exit_on_rejected("docs_run"):
        try:
            _write_outputs(((save_snapshot, result, out_json),))
        except BaseException:
            _report_after_failed_snapshot(result, out_md)
            raise
    _write_outputs(((write_run_report, result, out_md),))


def _report_after_failed_snapshot(result: dict, out_md: Path) -> None:
    """Write the report; an unwritable path prints its ``cannot write`` line, a crash is logged with its traceback."""
    try:
        _write_outputs(((write_run_report, result, out_md),))
    except SystemExit:  # _write_outputs printed the line; the snapshot's failure stands
        pass
    except Exception:  # logged with its traceback; the snapshot's failure decides the exit (#829)
        logger.exception("the report %s could not be written after the snapshot failed", out_md)


def cmd_run(args: argparse.Namespace) -> None:
    """Run benchmark and save snapshot + report."""
    root = Path(args.root).resolve()
    spec_path = Path(args.spec).resolve()
    out_json = Path(args.out_json).resolve()
    out_md = Path(args.out_md).resolve()

    result = _run_or_exit(root, spec_path)
    _write_snapshot_and_report(result, out_json, out_md)
    print(json.dumps(result["summary"], indent=2))

    # Strict mode: check hard gate and critical bands
    if args.strict:
        # Re-load spec for gate checks (run_benchmark loads internally)
        import yaml
        spec = yaml.safe_load(spec_path.read_text(encoding="utf-8"))
        if spec is None:
            spec = {}
        elif not isinstance(spec, dict):
            raise ValueError("Spec must be a YAML mapping/dict")

        from dokimi.gate.score_gate import check_gate
        from dokimi.gate.critical_bands import check_critical_bands

        try:
            hard_gate = check_gate(result["summary"], spec, "hard")
            bands = check_critical_bands(result["summary"], spec)
        except ValueError as exc:
            raise InputError(f"{spec_path}: {exc}") from exc
        hard_score = hard_gate.require("score")

        # Exit 1 if hard gate fails
        if hard_gate.enabled and not hard_gate.passed:
            print(f"\n❌ HARD GATE FAILED: score {hard_score.value:.4f} < {hard_score.threshold:.4f}", file=sys.stderr)
            sys.exit(EXIT_FAILURE)

        # Exit 1 if any critical band violated
        if bands.blocking:
            print("\n❌ CRITICAL BAND VIOLATIONS:", file=sys.stderr)
            for c in bands.failures:
                print(f"  - {c.name}: {c.value:.4f} < {c.threshold:.4f}", file=sys.stderr)
            sys.exit(EXIT_FAILURE)

        # A score over no document passes any gate set at 0 or switched off.
        if not result["summary"].get("docs"):
            print(f"\n❌ incomplete: no document was measured under {root} (0 docs)", file=sys.stderr)
            sys.exit(EXIT_FAILURE)


def _load_compare_spec(spec_path: Path) -> dict | None:
    """The `compare --spec` mapping; any unreadable or wrong-shape spec is a ``CompareInputError`` naming the file."""
    import yaml

    try:
        spec_data = yaml.safe_load(spec_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError, yaml.YAMLError) as exc:
        raise CompareInputError(f"Invalid spec {spec_path}: {exc}") from exc
    if spec_data is not None and not isinstance(spec_data, dict):
        raise CompareInputError(f"Invalid spec {spec_path}: root must be a mapping")
    thresholds = (spec_data or {}).get("thresholds", {})
    if not isinstance(thresholds, dict):
        raise CompareInputError(f"Invalid spec {spec_path}: `thresholds` must be a mapping")
    regressions = thresholds.get("regressions", {})
    if not isinstance(regressions, dict):
        raise CompareInputError(f"Invalid spec {spec_path}: `thresholds.regressions` must be a mapping")
    for name, value in regressions.items():
        if not _non_negative_number(value):
            raise CompareInputError(
                f"Invalid spec {spec_path}: `thresholds.regressions.{name}` must be a finite non-negative number, got {value!r}"
            )
    return spec_data


def _non_negative_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def cmd_compare(args: argparse.Namespace) -> None:
    """Compare two snapshots and show regression analysis."""
    from dokimi.runs.baseline import resolve_ref

    base = resolve_ref(args.base, "docs_run").resolve()
    cand = Path(args.candidate).resolve()
    spec_path = Path(args.spec).resolve() if args.spec else None
    out_json = Path(args.out_json).resolve()
    out_md = Path(args.out_md).resolve()

    try:
        spec_data = _load_compare_spec(spec_path) if spec_path else None
        result = compare_snapshots(base, cand, spec=spec_data)
    except CompareInputError as exc:
        raise InputError(str(exc)) from exc
    _write_outputs(((write_json, result, out_json), (write_compare_report, result, out_md)))
    print(json.dumps(result["diff"], indent=2))


def register(sub, positive_int) -> None:
    """Add the `docs` group: `docs check` (was `run`) and `docs compare` (was `compare`), #94 M3."""
    docs_p = sub.add_parser("docs", help="Static docs checks: the benchmark spec and saved snapshots")
    docs_sub = docs_p.add_subparsers(dest="docs_cmd", required=True)
    check_p = docs_sub.add_parser("check", help="Run the static benchmark spec and save a snapshot")
    check_p.add_argument("--root", default=".", help="Repository root the benchmark spec is run against (default: .)")
    check_p.add_argument("--spec", default="benchmarks/spec.v1.yaml",
                         help="Benchmark spec to run (default: benchmarks/spec.v1.yaml)")
    cli_flags.add(check_p, "output", "--out", dest="out_json", default="baselines/current.json",
                  help="Snapshot JSON path (default: baselines/current.json)")
    check_p.add_argument("--out-md", default="reports/current.md",
                         help="Markdown report path (default: reports/current.md)")
    check_p.add_argument("--strict", action="store_true", help="Enable hard gate and critical bands (exit 1 on failure)")
    check_p.set_defaults(func=cmd_run)
    register_compare(docs_sub, positive_int)
    from dokimi.commands import llms_txt

    llms_txt.register(docs_sub, positive_int)


def register_compare(sub, positive_int) -> None:
    """Add the `docs compare` subparser."""
    cmp_p = sub.add_parser("compare", help="Compare two saved benchmark snapshots")
    cli_flags.add(cmp_p, "baseline", "--baseline", required=True, dest="base", metavar="baseline:NAME|FILE",
                  help="The snapshot to compare against (the baseline), or baseline:NAME for the "
                       "docs_run.v1 snapshot of the run a runs baseline points to")
    cmp_p.add_argument("--candidate", required=True,
                       help="Snapshot to compare against the baseline")
    cmp_p.add_argument("--spec", default=None, help="Spec file for regression thresholds")
    cli_flags.add(cmp_p, "output", "--out", dest="out_json", default="reports/compare.json",
                  help="Comparison JSON path (default: reports/compare.json)")
    cmp_p.add_argument("--out-md", default="reports/compare.md",
                       help="Markdown comparison report path (default: reports/compare.md)")
    cmp_p.set_defaults(func=cmd_compare)
