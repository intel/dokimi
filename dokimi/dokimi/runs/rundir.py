# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A run's own directory: ``run.json``, its plan, its result and its artifacts together (#94 R2).

:func:`open_run` makes the directory and writes ``run.json`` (``run.v1``) with status ``running``.
Used as a context manager, the :class:`RunDir` records how the run ended. On a stop (SIGTERM or
SIGHUP, ``KeyboardInterrupt``, the spend cap, a run-wide CLI failure) ``run.json`` says ``incomplete``
and, when the run has a plan, ``result.v1.json`` has ``not_run`` on every planned cell left; any
other exception makes it ``failed``; a ``sys.exit`` with a verdict's code ends the run by its cells.
Layout and rules: ``docs/run-directories.md``.
"""

from __future__ import annotations

import contextlib
import copy
import json
import signal
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import TracebackType
from typing import Any, Literal

from dokimi import process, process_hooks
from dokimi.artifacts import SCHEMA_VERSIONS, is_run_id, run_id, save_artifact
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE
from dokimi.runner.plan import STATUSES, completeness, plan_digest
from dokimi.files import InputError

#: The directory's own record, ``run.v1``.
RUN_FILE = "run.json"
Status = Literal["complete", "incomplete", "failed"]
#: The kinds a run writes itself, never through :meth:`RunDir.artifact_path`.
_OWN_KINDS = ("plan", "result", "run")
#: ``sys.exit`` codes of a run that ran (exit_codes.py: a verdict, inconclusive): its cells decide how it ended.
_RAN_EXITS = (None, 0, EXIT_FAILURE, EXIT_INCONCLUSIVE)
#: The options whose value is a credential: ``run.json`` keeps ``argv`` with that value replaced (``--opt=v`` too).
SECRET_OPTIONS = ("--github-token",)
#: What stands in ``argv`` for a credential's value.
REDACTED = "<redacted>"
StopReason = Literal["interrupted", "terminated", "spend_cap", "call_cap", "no_price", "run_stopped", "error"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _secret(option: str) -> bool:
    """Whether ``option`` names one of :data:`SECRET_OPTIONS`, also by the prefix argparse takes for it."""
    return len(option) > 2 and any(name.startswith(option) for name in SECRET_OPTIONS)


def redact_argv(argv: list[str]) -> list[str]:
    """``argv`` with the value of each option of :data:`SECRET_OPTIONS` (``--opt VALUE``, ``--opt=VALUE``)
    replaced by :data:`REDACTED`, so ``run.json`` (exported and shared with the run) holds no credential."""
    out: list[str] = []
    hide = False
    for arg in argv:
        option, eq, _value = arg.partition("=")
        if hide:
            out.append(REDACTED)
        elif eq and option.startswith("--") and _secret(option):
            out.append(f"{option}={REDACTED}")
        else:
            out.append(arg)
        hide = not hide and not eq and _secret(arg)
    return out


def open_run(root: Path | str, name: str | None = None, out_dir: Path | str | None = None) -> RunDir:
    """Make a run's directory and write its ``run.json`` with status ``running``.

    The directory is ``out_dir`` when given (``--out-dir`` is the run directory, #591), else
    ``<root>/<name>``, else ``<root>/<run_id>`` (:func:`dokimi.artifacts.run_id`). A run never
    writes into another run's directory: the directory must not exist or be an empty directory
    (one ``runs rm`` emptied), and ``run.json`` is created exclusively, so of two runs racing for one
    directory one gets it.

    Raises:
        InputError: ``name`` is not one path segment of a run id's characters; ``name`` and
            ``out_dir`` are both given (a name is unique only under the root); the directory
            exists and is not an empty directory, or another run claimed it;
            the directory cannot be made (a parent is a file, no permission); ``run.json`` cannot be
            written (a full disk). A filesystem error or a stop in that first write leaves nothing
            behind: ``run.json`` and a directory made here are removed, so the same name or output
            directory can be retried. A record ``save_artifact`` refuses (a malformed ``DOKIMI_RUN_ID``
            in library use) is kept in the directory when possible, usually at ``run.json.rejected``.
            Its error reports the location or the failure to preserve it.
    """
    path = run_path(root, name, out_dir)
    made = _claim(path)
    run = RunDir(path, {"name": name, "argv": redact_argv(sys.argv[1:]), "started_at": _now(), "finished_at": None,
                        "status": "running", "stop": None})
    try:
        run._save(run._record)
    except OSError as exc:  # give the claim back, so the same name can be tried again
        _release(path, made=made)
        raise InputError(f"cannot write {path / RUN_FILE}: {exc.strerror or exc}") from exc
    except BaseException:
        _release(path, made=made)
        raise
    return run


def run_path(root: Path | str, name: str | None = None, out_dir: Path | str | None = None) -> Path:
    """The directory :func:`open_run` gives a run, so a command can check it before it writes anything.

    Raises:
        InputError: ``name`` is not one path segment of a run id's characters, or ``name`` and
            ``out_dir`` are both given, as :func:`open_run` says.
    """
    if name is not None and not is_run_id(name):
        raise InputError(f"run name {name!r}: 1-128 letters, digits, '.', '_' or '-', starting with a "
                         "letter or a digit (docs/run-directories.md)")
    if name is not None and out_dir is not None:
        raise InputError("a run name names its directory under the runs root; with an output directory "
                         "the directory is that one: give one of them (docs/run-directories.md)")
    return Path(out_dir) if out_dir is not None else Path(root) / (name or run_id())


def in_a_run(path: Path, home: Path) -> bool:
    """Whether ``path`` is in the run directory ``home`` or in any directory holding a ``run.json``, once
    ``..`` and symlinks are resolved: a file written there could replace a run's record, plan or result.

    Raises:
        OSError: a path cannot be resolved; RuntimeError: a symlink loop, before Python 3.13.
    """
    real = path.resolve()
    return real.is_relative_to(home.resolve()) or any((parent / RUN_FILE).exists() for parent in real.parents)


def refuse_copies(home: Path, copies: list[tuple[str, str | Path | None]]) -> None:
    """Refuse each ``(flag, path)`` copy a run writes outside its directory ``home`` that is in a run
    directory (:func:`in_a_run`), where it could replace the run's own files, or that would hold ``home``,
    which the run makes a directory. A ``None`` path is not given.

    Raises:
        InputError: such a copy, or a path that cannot be resolved.
    """
    for flag, path in copies:
        if path is None:
            continue
        try:
            inside = in_a_run(Path(path), home)
            holds = home.resolve().is_relative_to(Path(path).resolve())
        # A symlink loop raises RuntimeError before Python 3.13.
        except (OSError, RuntimeError) as exc:
            raise InputError(f"cannot resolve {flag} {path}: {exc}") from exc
        if inside:
            raise InputError(f"{flag} {path} is in a run directory, where it could replace the run's own files: "
                             "give a file outside every run directory (docs/run-directories.md)")
        if holds:
            raise InputError(f"{flag} {path} holds the run directory {home}, which the run makes a directory: "
                             "give a file outside every run directory (docs/run-directories.md)")


def _release(path: Path, *, made: bool) -> None:
    """Remove the ``run.json`` :func:`_claim` created, and the directory if it made it. The run.json
    is this call's own whatever it holds (the claim is exclusive), and no caller got a RunDir to end
    it: a record published before the failure would say ``running`` for good."""
    with contextlib.suppress(OSError):  # best effort: the error being raised says what went wrong
        (path / RUN_FILE).unlink(missing_ok=True)
        if made:
            path.rmdir()


def refuse_taken(path: Path) -> None:
    """Refuse ``path`` as :func:`open_run` does when it exists and is not an empty directory, so a command
    can check it before it writes anything; the claim in :func:`open_run` still decides a race.

    Raises:
        InputError: ``path`` exists and is not an empty directory, or cannot be listed.
    """
    try:
        free = not path.exists() or (path.is_dir() and not any(path.iterdir()))
    except OSError as exc:
        raise InputError(f"cannot make run directory {path}: {exc.strerror or exc}") from exc
    if not free:
        raise InputError(_taken(path))


def _taken(path: Path) -> str:
    return f"run directory {path} already exists: a run never writes into another run's directory"


def _claim(path: Path) -> bool:
    """Create ``path`` (or take an empty directory there), then create its
    ``run.json`` exclusively: the file, not the directory, decides which run owns it. Whether
    the directory was made here."""
    made = False
    taken = _taken(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)  # a parent that is a file raises FileExistsError here
    except OSError as exc:
        raise InputError(f"cannot make run directory {path}: {exc.strerror or exc}") from exc
    try:
        try:
            path.mkdir()
            made = True
        except FileExistsError:
            if not (path.is_dir() and not any(path.iterdir())):
                raise InputError(taken) from None
        with open(path / RUN_FILE, "x", encoding="utf-8", errors="replace"):
            pass
    except FileExistsError:
        raise InputError(taken) from None
    except OSError as exc:  # no permission to make, list or write the directory
        if made:  # give back the directory made here (a full disk), so the same name can be tried again
            with contextlib.suppress(OSError):
                path.rmdir()
        raise InputError(f"cannot make run directory {path}: {exc.strerror or exc}") from exc
    return made


class RunDir:
    """One run's directory, made by :func:`open_run`; its methods may be called from any thread.

    In a ``with`` block, a block that ends normally finishes the run, ``complete`` or ``incomplete``
    by its cells, unless :meth:`finish` was called; a block that raises records the stop and re-raises.
    """

    def __init__(self, path: Path, record: dict[str, Any]) -> None:
        self.path = path
        self._record = record
        self._listed: dict[str, str] = {}  # path relative to the directory -> its kind
        self._plan: dict[str, Any] | None = None
        self._planned: dict[str, None] = {}  # the plan's cell ids, in its order
        self._cells: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()  # _end asks _own_path for the result under it
        self._hooked = False
        self._signal: int | None = None  # the terminating signal that stopped the block

    @property
    def status(self) -> str:
        """``running`` until the run ends, then ``complete``, ``incomplete`` or ``failed``."""
        return str(self._record["status"])

    def artifact_path(self, kind: str) -> Path:
        """Where the run keeps its ``kind`` artifact: ``<schema_version>.json`` in the directory
        (``arms.v1.json``). ``run.json`` lists it, by its relative path, once the run ends and
        the file is there. ``KeyError`` for an unregistered kind, as :func:`save_artifact`;
        ``ValueError`` for a kind the run writes itself (a plan saved past it reads as measured)."""
        if kind in _OWN_KINDS:
            raise ValueError(f"run {self.path} writes its {kind} itself: save a plan with write_plan")
        return self._own_path(kind)

    def _own_path(self, kind: str) -> Path:
        name = f"{SCHEMA_VERSIONS[kind]}.json"
        with self._lock:
            self._listed.setdefault(name, kind)
        return self.path / name

    def add_artifact(self, kind: str, path: Path | str) -> None:
        """List ``path``, a ``kind`` artifact the run saved below its directory (a cell's own file in a
        subdirectory), in ``run.json`` once the run ends and the file is there, as :meth:`artifact_path` does.

        Raises:
            ValueError: a kind the run writes itself, or a path that is not below the directory (``..``
                included): ``run.json`` lists paths relative to the directory (run.v1).
        """
        if kind in _OWN_KINDS:
            raise ValueError(f"run {self.path} writes its {kind} itself")
        rel = Path(path).relative_to(self.path)  # ValueError for a path elsewhere
        if ".." in rel.parts or not rel.parts:
            raise ValueError(f"{path} is not below run directory {self.path}")
        with self._lock:
            self._listed.setdefault(rel.as_posix(), kind)

    def write_plan(self, plan: dict[str, Any]) -> dict[str, Any]:
        """Save ``plan`` (``plan.v1``) as the run's plan, whose cells a stop marks ``not_run``;
        return what was written.

        Raises:
            ValueError: the run has already ended (its result would not cover the plan).
        """
        with self._lock:  # held across the save, so a finish in another thread sees the plan or none
            self._running()
            snapshot = copy.deepcopy(plan)
            planned = dict.fromkeys(c["cell_id"] for c in snapshot["cells"])
            path = self._own_path("plan")
            try:
                written = save_artifact("plan", snapshot, path)
                self._plan, self._planned = written, planned
            except BaseException:  # a stop after the save published the plan: the run takes it, so its result covers it
                if _holds(path, snapshot):  # by digest, which leaves the envelope out: no run_id() to fail here
                    self._plan, self._planned = snapshot, planned
                raise
        return copy.deepcopy(written)  # the caller's copy shares nothing with the run's

    def _running(self) -> None:
        if self._record["status"] != "running":
            raise ValueError(f"run {self.path} has already ended: {self._record['status']}")

    def record_cell(self, cell_id: str, status: str, *, model: str | None = None,
                    detail: str | None = None) -> None:
        """Give a planned cell its ``result.v1`` status; a later call for the cell replaces it.

        Raises:
            ValueError: ``status`` is not a ``result.v1`` status, the plan has no such cell, or the
                run has already ended (its result is written).
        """
        if status not in STATUSES:
            raise ValueError(f"{status!r} is not a result.v1 status: {', '.join(STATUSES)}")
        with self._lock:
            self._running()
            if cell_id not in self._planned:
                raise ValueError(f"cell {cell_id!r} is not in the plan of run {self.path}")
            self._cells[cell_id] = {"cell_id": cell_id, "status": status, "model": model, "detail": detail}

    def finish(self, status: Status) -> None:
        """End the run: ``result.v1.json`` when it has a plan, then ``run.json`` with ``status``.

        A run a signal stopped ends ``incomplete``, ``terminated``, whatever ``status`` says: the
        block may have caught the stop before it called this.

        Raises:
            ValueError: the run has already ended, or ``status`` is ``complete`` while a planned
                cell has no measured status (result.v1: such a run is not complete).
        """
        self._end(status, None)

    def _end(self, status: Status | None, stop: dict[str, str | None] | None) -> None:
        """``status`` None: ``complete`` or ``incomplete`` by the cells, decided under the lock that
        also writes the result, so a cell recorded meanwhile cannot make the two disagree."""
        with self._lock:
            self._running()
            if self._signal is not None:  # read under the lock: a signal before it wins over any status chosen earlier
                status, stop = "incomplete", {"reason": "terminated",
                                              "detail": f"{signal.Signals(self._signal).name}: the run stops"}
            measured = True  # a run with no plan has no cell to measure
            if self._plan is not None:
                result = self._result(self._plan, stop)
                measured = completeness(self._plan, result).complete
                if status == "complete" and not measured:
                    raise ValueError(f"run {self.path} is not complete: planned cells have no measured "
                                     "status (result.v1)")
                save_artifact("result", result, self._own_path("result"))
            if status is None:
                status = "complete" if measured else "incomplete"
            ended = {**self._record, "status": status, "finished_at": _now(), "stop": stop}
            self._save(ended)
            self._record = ended  # only once on disk: a failed write leaves the run running, to be recorded again

    def _result(self, plan: dict[str, Any], stop: dict[str, str | None] | None) -> dict[str, Any]:
        left = f"the run stopped before this cell ({stop['reason']})" if stop else None
        cells = [self._cells.get(cid) or {"cell_id": cid, "status": "not_run", "model": None, "detail": left}
                 for cid in self._planned]
        return {"generated_at": _now(), "plan_digest": plan_digest(plan), "cells": cells}

    def _save(self, record: dict[str, Any]) -> None:
        listed = [{"kind": kind, "path": rel} for rel, kind in self._listed.items() if (self.path / rel).is_file()]
        save_artifact("run", {**record, "artifacts": listed}, self.path / RUN_FILE)

    def __enter__(self) -> RunDir:
        """On the main thread, until the block ends, the terminating-signal handler of
        :mod:`dokimi.process` (the CLI installs it) raises :class:`dokimi.process.ShuttingDown` in
        the block once it has killed the child process groups (:mod:`dokimi.process_hooks`)."""
        if threading.current_thread() is threading.main_thread():
            process_hooks.add_notice(self._on_notice)
            process_hooks.add(self._on_signal)
            self._hooked = True
        return self

    def _on_notice(self, signum: int) -> None:  # in the signal handler: never blocks, never raises
        self._signal = signum  # before the child groups are killed: an end that reads it after this is terminated

    def _on_signal(self, signum: int) -> None:  # after the kills; _on_notice has recorded the signal
        raise process.ShuttingDown(f"{signal.Signals(signum).name}: the run stops")

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None,
                 tb: TracebackType | None) -> None:
        """Record how the run ended, then deliver a signal that stopped it again, so the
        process ends as it would have without the run directory."""
        try:
            try:
                self._end_unless_ended(exc)
            except BaseException as late:  # a stop while the end is written (the hook is still on)
                self._unhook()
                self._end_unless_ended(late)
                raise
        finally:
            self._unhook()
            if self._signal is not None:
                signal.raise_signal(self._signal)

    def _end_unless_ended(self, exc: BaseException | None) -> None:
        """End the run as ``exc`` says, unless it has ended (another thread's finish): checked under
        the lock that ends it, so the two cannot both try."""
        with self._lock:
            if self._record["status"] == "running":
                self._end(*self._how_ended(exc))

    def _how_ended(self, exc: BaseException | None) -> tuple[Status | None, dict[str, str | None] | None]:
        """How ``exc`` ends the run; a signal, also one the block caught, is _end's to apply."""
        if exc is None or (isinstance(exc, SystemExit) and exc.code in _RAN_EXITS):
            return None, None  # by the cells (_end)
        return _ending(exc)

    def _unhook(self) -> None:
        if self._hooked:
            process_hooks.remove(self._on_signal)
            process_hooks.remove_notice(self._on_notice)
            self._hooked = False


def _holds(path: Path, plan: dict[str, Any]) -> bool:
    """Whether the file at ``path`` is ``plan`` (by its digest): a save of it got as far as publishing."""
    try:
        return plan_digest(json.loads(path.read_text(encoding="utf-8"))) == plan_digest(plan)
    except (OSError, ValueError, RecursionError, AttributeError):  # missing, not JSON, too deep, or not an object
        return False


def _ending(exc: BaseException) -> tuple[Status, dict[str, str | None]]:
    """How an exception that left a run's block ends it: ``incomplete`` with the stop's reason
    for the stops #94 R2 names, ``failed`` with ``error`` for anything else."""
    from dokimi.eval.arm_stop import RunStopped
    from dokimi.novelty.client import SpendCapReached

    detail = str(exc) or None
    if isinstance(exc, SpendCapReached):
        return "incomplete", {"reason": exc.reason if exc.reason in ("no_price", "call_cap") else "spend_cap", "detail": detail}
    stops: tuple[tuple[type[BaseException], StopReason], ...] = (
        (KeyboardInterrupt, "interrupted"), (process.ShuttingDown, "terminated"), (RunStopped, "run_stopped"))
    for kind, reason in stops:
        if isinstance(exc, kind):
            return "incomplete", {"reason": reason, "detail": detail}
    return "failed", {"reason": "error", "detail": f"{type(exc).__name__}: {exc}"}
