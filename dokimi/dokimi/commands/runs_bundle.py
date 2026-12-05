# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""runs export | import: move a run directory between machines as one verified bundle (#94 §2.3,
R3), and point a baseline at the run it brings. Never spends."""

from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path
from typing import Any, NoReturn

from dokimi import cli_flags
from dokimi.artifacts import is_run_id
from dokimi.exit_codes import EXIT_INFRA, EXIT_INVALID, EXIT_USAGE
from dokimi.runs import baseline, bundle
from dokimi.runs.scan import existing_root, plain, runs_root
from dokimi.files import InputError


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def cmd_runs_export(args: argparse.Namespace) -> None:
    """Write the bundle of one run directory to stdout; what it holds goes to stderr."""
    root = existing_root().path
    if sys.stdout.isatty():  # as `docker save`: a terminal is no place for a gzipped tar
        raise InputError("runs export writes the bundle to stdout, which is a terminal here: redirect it "
                         "(runs export RUN > bundle.tgz)")
    found = bundle.collect(root, bundle.resolve(root, args.run))
    data = io.BytesIO()  # all of it first: a refusal never leaves half a bundle on stdout
    bundle.write(found.bundle, data)
    sys.stdout.buffer.write(data.getvalue())
    sys.stdout.buffer.flush()
    b = found.bundle
    print(f"exported run {b.run_id} from {plain(found.directory.as_posix())}/: "
          f"{_count(len(b.files), 'file')}, {b.size_bytes:,} bytes; plan {b.plan_digest}, "
          f"result sha256:{b.result_sha256}", file=sys.stderr)
    if found.left_out:
        print(f"left out: {_count(len(found.left_out), 'artifact')} with this run_id that {bundle.RUN_FILE} "
              f"does not list (first: {plain(found.left_out[0].as_posix())})", file=sys.stderr)
    if found.unlisted:
        print(f"left out: {_count(len(found.unlisted), 'file')} in the run directory that {bundle.RUN_FILE} "
              f"does not list (first: {plain(found.unlisted[0].as_posix())})", file=sys.stderr)
    if found.unreadable:
        n = len(found.unreadable)
        print(f"left out: {n} {'directory' if n == 1 else 'directories'} in the run directory that cannot be "
              f"listed (first: {plain(found.unreadable[0].as_posix())})", file=sys.stderr)


def _import_root(args: argparse.Namespace) -> Path:
    """The runs root, made when it is the default ``results/`` and missing (a fresh CI runner); a
    ``DOKIMI_RUNS_DIR`` that does not exist is refused, as every ``runs`` command refuses it."""
    root = runs_root()
    if not root.exists():
        try:
            root.path.mkdir(exist_ok=True)  # another import may make it since exists(); a file there still fails
        except OSError as exc:  # exit 5, as a run that cannot be written: one line, no traceback
            where = root.path.as_posix()
            _infra(args, {"root": where}, f"runs root {plain(where)}: cannot make it: {exc.strerror or exc}")
    return root.path


def _check_baseline_flags(args: argparse.Namespace) -> None:
    """Refuse a bad ``--as`` or ``--expect-previous`` before anything is written."""
    if args.as_name is None:
        if args.expect_previous is not None:
            raise InputError("--expect-previous needs --as NAME: it is the compare-and-swap of that pointer")
        return
    baseline.check_name(args.as_name)
    if args.expect_previous is not None and not is_run_id(args.expect_previous):
        raise InputError(f"--expect-previous {plain(args.expect_previous)!r} is not a run id")


def _check_store(args: argparse.Namespace) -> None:
    """``--as``: refuse before the run is written what ``baseline.save`` refuses by the store: a name
    that differs from a saved one only in case, a ``.baselines/`` that is a link or cannot be locked."""
    root = runs_root()
    if args.as_name is None or not root.exists():  # no root yet: no store either
        return
    folded = args.as_name.casefold()
    other = next((p.name for p in baseline.listed(root.path).pointers
                  if p.name != args.as_name and p.name.casefold() == folded), None)
    if other is not None:
        raise InputError(f"baseline {args.as_name} differs from baseline {plain(other)} only in case, "
                         "which Windows and macOS read as one name")


def _fail(args: argparse.Namespace, data: dict, message: str, code: int, **status: object) -> NoReturn:
    from dokimi import cli_output
    if args.json:
        cli_output.emit_leaf("runs import", data, status="failed", **status)
    else:
        print(f"Error: {message}", file=sys.stderr)
    sys.exit(code)


def _infra(args: argparse.Namespace, data: dict, message: str) -> NoReturn:
    """A run or a pointer that could not be written: exit 5, as ``runs baseline save`` exits (#94 §2.6)."""
    from dokimi import cli_output
    _fail(args, data, message, EXIT_INFRA, reason="infra", error=cli_output.error_object("infra", message))


def _point(args: argparse.Namespace, root: Path, run_id: str, data: dict) -> baseline.Saved | None:
    """``--as``: point the baseline at the run, a compare-and-swap with ``--expect-previous``."""
    from dokimi import cli_output
    if args.as_name is None:
        return None
    try:
        return baseline.save(root, args.as_name, run_id, args.expect_previous)
    except baseline.Conflict as conflict:  # exit 4, a stale baseline, as `runs baseline save` (§2.6)
        _fail(args, {**data, "expected": conflict.expected, "found": conflict.found},
              f"run {run_id} is imported, but {conflict}", EXIT_INVALID, verdict="invalid", reason="stale_baseline")
    except InputError as exc:  # a store that changed since _check_store, or cannot be locked for a write
        message = f"run {run_id} is imported, but {exc}"
        _fail(args, data, message, EXIT_USAGE, reason=message, error=cli_output.error_object("input", message))
    except OSError as exc:
        _infra(args, data, f"run {run_id} is imported, but baseline {args.as_name}: cannot write: "
                           f"{exc.strerror or exc}")


def cmd_runs_import(args: argparse.Namespace) -> None:
    """Check a bundle, write its run under the runs root (nothing when it is there, identical), and
    with ``--as`` point a baseline at it."""
    _check_baseline_flags(args)
    found = bundle.read(Path(args.bundle))  # before the root is made: a refused bundle writes nothing
    _check_store(args)
    root = _import_root(args)
    data: dict[str, Any] = {
        "root": root.as_posix(), "run_id": found.run_id, "path": None, "written": False,
        "files": sorted(found.files), "size_bytes": found.size_bytes,
        "plan_digest": found.plan_digest, "result_sha256": found.result_sha256, "baseline": None}
    try:
        installed = bundle.install(root, found)
    except OSError as exc:
        _infra(args, data, f"run {found.run_id}: cannot write: {exc.strerror or exc}")
    data.update(path=installed.path.as_posix(), written=installed.written)
    saved = _point(args, root, found.run_id, data)
    if saved is not None:
        data["baseline"] = {"name": saved.name, "previous": saved.previous}
    _print_import(args, data, saved)


def _print_import(args: argparse.Namespace, data: dict, saved: baseline.Saved | None) -> None:
    from dokimi import cli_output
    if args.json:
        cli_output.emit_leaf("runs import", data, summary={"written": data["written"]})
        return
    where = plain(f"{data['root'].rstrip('/')}/{data['path']}/")
    if data["written"]:
        print(f"imported run {data['run_id']} into {where}: {_count(len(data['files']), 'file')}, "
              f"{data['size_bytes']:,} bytes; plan {data['plan_digest']}, result sha256:{data['result_sha256']}")
    else:
        print(f"run {data['run_id']} is already in {where}, as the bundle holds it: nothing written")
    if saved is not None:
        before = "none" if saved.previous is None else plain(saved.previous) or "(empty)"
        print(f"saved baseline {saved.name} -> {saved.run_id}; before: {before}")


def register(runs_sub: argparse._SubParsersAction) -> None:
    export_p = runs_sub.add_parser(
        "export",
        help="Write one run directory (run.json, its plan, result and artifacts) to stdout as a bundle, "
             "a gzipped tar that runs import checks: runs export RUN > bundle.tgz. Reads only.")
    export_p.add_argument("run", metavar="RUN|baseline:NAME",
                          help="A run_id from runs list whose artifacts include a run.json, or "
                               "baseline:NAME for the run a baseline points to")
    export_p.set_defaults(func=cmd_runs_export, cli_kind="runs export")

    import_p = runs_sub.add_parser(
        "import",
        help="Check a bundle from runs export (each file's sha256, each artifact's schema, the plan "
             "digest) and write its run under the runs root; nothing is written when a check fails, "
             "and nothing when that run is there already, identical")
    import_p.add_argument("bundle", metavar="BUNDLE", help="The .tgz runs export wrote")
    cli_flags.add(import_p, "baseline", "--as", metavar="NAME", dest="as_name",
                  help="Point the baseline NAME at the imported run, as runs baseline save does")
    cli_flags.add(import_p, "baseline", "--expect-previous", metavar="RUN_ID",
                  help="With --as: point it only while NAME points to RUN_ID (exit 4 otherwise, the "
                       "pointer left as it was and the run imported)")
    cli_flags.add(import_p, "output", "--json", action="store_true",
                  help="Print cli_output.v1 on stdout (the run, its files and the baseline under data)")
    import_p.set_defaults(func=cmd_runs_import, emits_cli_output=True, cli_kind="runs import")
