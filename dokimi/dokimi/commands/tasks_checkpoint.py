# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Opt-in task checkpoint and verifier-only CLI operations."""
from __future__ import annotations

import argparse
import errno
import sys
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path

from dokimi.exit_codes import EXIT_FAILURE
from dokimi.files import InputError


@contextmanager
def locked_run(output: Path, *, description: str = "resumable task output") -> Iterator[None]:
    output.mkdir(parents=True, exist_ok=True)
    with (output / ".task-run.lock").open("ab") as lock:
        try:
            if sys.platform == "win32":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in {errno.EACCES, errno.EAGAIN}:
                raise
            raise InputError(f"{description} is in use: {output}") from exc
        yield


def run_matrix(runner, resume: bool) -> dict:
    if resume:
        from dokimi.harnesses.task_journal import TaskJournal
        runner.journal = TaskJournal.open(runner)
    return runner.run()


def cmd_regrade(args: argparse.Namespace) -> None:
    from dokimi import cli_output
    from dokimi.harnesses.regrade import regrade
    from dokimi.harnesses.task_journal import reusable
    from dokimi.harnesses.tasks import load_task

    try:
        with cli_output.quiet_stdout() if args.json else nullcontext():
            result = regrade(Path(args.receipt), load_task(Path(args.task)), Path(args.out_dir))
    except (OSError, ValueError) as exc:
        raise InputError(f"cannot regrade submission: {exc}") from exc
    row = result["data"]["result"]
    complete = reusable(row)
    artifact = str(Path(args.out_dir) / "regrade.json")
    if args.json:
        cli_output.emit_leaf("tasks regrade", result, status="complete" if complete else "failed",
                             reason=None if complete else "verifier-only measurement failed",
                             artifacts={"regrade": artifact})
    else:
        print(f"Saved verifier-only measurement: {artifact}")
    if not complete:
        raise SystemExit(EXIT_FAILURE)


def add_regrade(sub) -> None:
    parser = sub.add_parser("regrade", help="Run the Docker verifier on a saved file submission")
    parser.add_argument("--receipt", required=True, help="submission.json from a resumable attempt")
    parser.add_argument("--task", required=True, help="Task directory, optionally with revised verifier files")
    parser.add_argument("--out-dir", required=True, help="New directory for the verifier-only measurement")
    parser.add_argument("--json", action="store_true", help="Print the verifier measurement as JSON")
    parser.set_defaults(func=cmd_regrade, emits_cli_output=True, cli_kind="tasks regrade")
