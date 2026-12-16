# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The run directory of ``evaluate`` and ``benchmark run|batch`` (#94 R2, R-5; docs/run-directories.md).

The pipeline writes into its output directory as before: the cached personas and questions, the answers,
the eval and the report. Each pipeline run, one target and rep, is two planned cells, its baseline and its
docs arm; once it ends, the files it wrote there are copied into the run directory, which lists them: as
they were when the pipeline returned, if it did.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

from dokimi.artifacts import SCHEMA_VERSIONS, safe_file_name
from dokimi.files import InputError
from dokimi.orchestrator.arm_answering import BASELINE_ARM, DOCS_ARM, Checkpoint
from dokimi.runner.plan import cell_id
from dokimi.runs.rundir import RUN_FILE, RunDir

#: The pipeline's files a run directory gets, by kind: the attribute of ``EvaluationPipeline`` naming each.
_KEPT = (("questions", "questions_path"), ("answers", "answers_path"), ("eval", "eval_path"))
#: The subdirectories the pipeline writes in its output directory (``EvaluationPipeline``'s paths).
_PIPELINE_DIRS = ("personas", "questions", "answers", "eval", "reports")
#: The report is markdown, of no artifact kind: copied, not listed in run.json (a bundle moves listed kinds).
REPORT_NAME = "report.md"
#: The answers a stopped run kept in its checkpoint (``arms.v1``, #1004).
PARTIAL_NAME = "answers.partial.json"


@dataclass(frozen=True)
class Target:
    """One target the run evaluates: its key (the plan's task), doc source and the question source given, the
    file that source resolves to, whose content its suite's hash takes, and the library id given for the source
    (``--context7-id``), which makes it another subject."""

    key: str
    doc_source: str
    questions: str | None = None
    questions_file: Path | None = None
    library_id: str | None = None

    @property
    def subject(self) -> str:
        """The plan's subject id: the doc source, with ``;id=`` of the library given, as an ``mcp:`` source has."""
        return f"{self.doc_source};id={self.library_id}" if self.library_id else self.doc_source


def golden_set(questions_root: str | Path | None, key: str) -> Path | None:
    """The golden set a run with ``--questions-root`` and no ``--questions``/``--questions-from`` answers:
    ``<root>/<key>_golden.json`` when it is a file, as ``EvaluationPipeline`` finds it; else None."""
    if not questions_root:
        return None
    found = Path(questions_root) / f"{key.lower()}_golden.json"
    return found if found.is_file() else None


def cached_set(out_dir: str | Path, key: str, force: bool) -> Path | None:
    """The questions an earlier run left in ``out_dir``, which a run without ``--questions-from`` answers ahead of
    ``--questions`` and in place of the golden set, which must equal it (``EvaluationPipeline._questions_step``,
    #687): ``<out>/questions/<key>.json``
    when it is a file and ``--force`` is not given; else None."""
    if force:
        return None
    found = Path(out_dir) / "questions" / f"{key}.json"
    return found if found.is_file() else None


def check_cached_set(out_dir: str | Path, key: str, golden: Path, golden_questions: list[dict[str, Any]],
                     refuse: Callable[[str], None]) -> None:
    """``benchmark preflight``: the set cached in ``out_dir`` must be the golden set, as the run requires (#687).
    Preflight takes no ``--force``, so it checks the run without one."""
    from dokimi.orchestrator.question_sets import load_questions_payload
    from dokimi.orchestrator.question_source import cache_unlike_golden

    cache = cached_set(out_dir, key, force=False)
    if cache is None:
        return
    try:
        cached = load_questions_payload(cache)
    except Exception as exc:  # noqa: BLE001 - the run refuses an unreadable cache too
        refuse(f"cached question set invalid: {cache} ({exc})")
        return
    if problem := cache_unlike_golden(cache, cached, golden, golden_questions):
        refuse(problem)


def refuse_out_dir_in_a_run(out_dir: Path | str, name: str | None) -> None:
    """The pipeline's output directory, and each subdirectory it writes there, must not be (or be in) a run
    directory, this run's included: its files would land among that run's own (docs/run-directories.md: a run
    never writes into another run's directory). ``name`` is the run's ``--name``; without one its directory is
    ``<runs root>/<run_id>``.

    Raises:
        InputError: the directory or one of its pipeline subdirectories is in this run's directory or in one
            holding a ``run.json``, or a path cannot be resolved.
    """
    from dokimi.artifacts import run_id
    from dokimi.runs.rundir import in_a_run
    from dokimi.runs.scan import runs_root

    path = Path(out_dir)
    home = runs_root().path / (name or run_id())
    try:
        inside = any(in_a_run(where, home) or (where / RUN_FILE).exists()
                     for where in (path, *(path / sub for sub in _PIPELINE_DIRS)))
    # A symlink loop raises RuntimeError before Python 3.13.
    except (OSError, RuntimeError) as exc:
        raise InputError(f"cannot resolve --out-dir {out_dir}: {exc}") from exc
    if inside:
        raise InputError(f"--out-dir {out_dir} is in a run directory, where the pipeline would write over that "
                         "run's files: give a directory outside every run directory (docs/run-directories.md)")


def source_in_the_run(doc_source: object, name: str | None) -> bool:
    """Whether a ``local:``/``okf:`` doc source is at, in, or holds this run's directory
    (:func:`~dokimi.runs.rundir.run_path`), which opening the run makes exist."""
    from dokimi.runs.rundir import run_path
    from dokimi.runs.scan import runs_root

    if not isinstance(doc_source, str):  # a blank or YAML-typed source (refused as such)
        return False
    prefix = next((p for p in ("local:", "okf:") if doc_source.startswith(p)), None)
    if prefix is None:
        return False
    home = run_path(runs_root().path, name)
    try:
        source, home = Path(doc_source[len(prefix):]).resolve(), home.resolve()
    # A symlink loop raises RuntimeError before Python 3.13; such a source is refused as missing anyway.
    except (OSError, RuntimeError, ValueError):
        return False
    return source.is_relative_to(home) or home.is_relative_to(source)


def refuse_shared_cell_dirs(keys: list[str]) -> None:
    """Each target of a batch writes to ``<key>/`` of the run directory under its file-safe name: two keys of one
    name (``foo+bar`` and ``foo-bar``, or two in another case, one directory on a case-insensitive file system)
    would write over each other's files.

    A key named as a file the run writes itself (``run.json``, ``plan.v1.json``, ``result.v1.json``, or one's
    ``.rejected``) would put its directory in that file's place, and ``.`` or ``..`` would write in the run
    directory itself or outside it, so they are refused as well.

    Raises:
        InputError: two keys share a directory name, or a key's is a file of the run's own, ``.`` or ``..``.
    """
    own = {name.casefold() for name in (RUN_FILE, *(f"{SCHEMA_VERSIONS[kind]}.json" for kind in ("plan", "result")))}
    seen: dict[str, str] = {}
    for key in keys:
        if safe_file_name(key) in (".", ".."):
            raise InputError(f"target {key!r} would write to {key}/, which is not a directory of the run's own: "
                             "rename it in the registry")
        if safe_file_name(key).casefold().removesuffix(".rejected") in own:
            raise InputError(f"target {key!r} would make the directory {safe_file_name(key)}/ in the place of the "
                             "run directory's own file of that name: rename it in the registry")
        if (other := seen.setdefault(safe_file_name(key).casefold(), key)) != key:
            raise InputError(f"targets {other!r} and {key!r} would share the directory {safe_file_name(key)}/ of "
                             "the run directory: run them in separate batches")


def plan(targets: list[Target], *, model: str, judge: str, reps: int = 1) -> dict[str, Any]:
    """The plan.v1 of a run: the baseline and docs cells of every target and rep, in the order they run.

    A suite's hash takes the content of the questions file the run answers (``--questions-from``, the output
    directory's cached set, ``--questions`` or the golden set of ``--questions-root``) with its source, so an
    edited file is another suite; a set the run makes is not there yet, so its suite's hash pins its source alone (the set's own hash is the questions file's ``question_set_hash``)."""
    cells = [_cell(arm, model, t.key, rep) for t in targets for rep in range(1, reps + 1)
             for arm in (BASELINE_ARM, DOCS_ARM)]
    return {
        "subjects": [{"id": source, "kind": "doc_source", "sha": None, "fingerprint": None}
                     for source in dict.fromkeys(t.subject for t in targets if _named(t.doc_source))],
        "suites": [{"id": t.key, "hash": _source_digest(t), "reasons": [_reason(t)]} for t in targets],
        "models": [model],
        "harnesses": ["pipeline"],
        "grader": {"id": f"judge:{judge}", "digest": None},
        "varied_variable": "context",
        "cells": cells,
        "budget": {"cells": len(cells)},
    }


def _named(source: object) -> bool:
    """A doc source the plan can name: a blank one (refused when its target runs) is no subject."""
    return isinstance(source, str) and bool(source.strip())


def _cell(arm: str, model: str, task: str, rep: int) -> dict[str, Any]:
    return {"cell_id": cell_id(arm, model, task, rep), "arm": arm, "model": model, "task": task, "rep": rep}


def _source_digest(target: Target) -> str:
    content = _file_digest(target.questions_file) if target.questions_file is not None else None
    key = json.dumps([target.key, target.doc_source, target.questions, content], default=str)
    return "sha256:" + hashlib.sha256(key.encode("utf-8", errors="surrogatepass")).hexdigest()


def _file_digest(path: Path) -> str | None:
    """The sha256 of a regular file's bytes; None for one that is not there or cannot be read."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    except OSError:
        return None


def _reason(target: Target) -> str:
    return f"questions from {target.questions}" if target.questions else "questions of the output directory"


class PipelineRun:
    """The cells of one ``evaluate`` or ``benchmark`` run in its run directory."""

    def __init__(self, run: RunDir, *, model: str) -> None:
        self.run = run
        self.model = model

    def new_cell(self, sub: str | None = None) -> PipelineCell:
        """A cell whose files go to ``sub/`` in the run directory, or to the run directory itself."""
        return PipelineCell(self.run.path / safe_file_name(sub) if sub else self.run.path)

    @contextlib.contextmanager
    def measure(self, cell: PipelineCell, key: str, rep: int = 1) -> Iterator[PipelineCell]:
        """``cell``, one pipeline run of target ``key``, runs in the block.

        A run that returns is ``inconclusive`` in both arms (scores, no verdict); one that raises an error is
        ``infra_error``; a stop (Ctrl-C, a signal) leaves both ``not_run``. The files it wrote are kept in
        each case, and the exception goes on."""
        try:
            yield cell
        except Exception as exc:
            self._keep(cell)
            self._record(key, rep, "infra_error", f"{type(exc).__name__}: {exc}")
            raise
        except BaseException:
            self._keep(cell)
            raise
        self._keep(cell)
        summary = ((cell.results or {}).get("steps") or {}).get("evaluation", {}).get("summary") or {}
        self._record(key, rep, "inconclusive", None, summary)

    def _record(self, key: str, rep: int, status: str, detail: str | None,
                summary: dict[str, Any] | None = None) -> None:
        for arm, avg in ((BASELINE_ARM, "without_avg"), (DOCS_ARM, "with_avg")):
            said = detail if summary is None or summary.get(avg) is None else f"average score {summary[avg]}"
            self.run.record_cell(cell_id(arm, self.model, key, rep), status, model=self.model, detail=said)

    def _keep(self, cell: PipelineCell) -> None:
        """Copy what the cell wrote, each file on its own; a copy that fails is warned about and the others are
        still made, so it never hides how the cell ended."""
        for kind, src, dest in cell.written():
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                cell.copy(src, dest)
            except OSError as exc:
                print(f"Warning: cannot copy {dest.name} into the run directory {self.run.path}: {exc}",
                      file=sys.stderr)
                continue
            if kind is not None:
                self.run.add_artifact(kind, dest)


class PipelineCell:
    """What one pipeline run wrote: the files named by the pipeline that changed while it ran, and its checkpoint."""

    def __init__(self, dest: Path | None = None) -> None:
        self.dest = dest  # set once the run directory is open, when the pipeline is made before it
        self.results: dict[str, Any] | None = None  # what EvaluationPipeline.run returned
        self._before: dict[Path, tuple[int, int, int] | None] = {}
        self._kinds: dict[Path, tuple[str | None, str]] = {}  # source -> (kind, name in the run directory)
        self._taken: dict[Path, bytes] = {}  # what each file held when the pipeline returned
        self._checkpoints: list[Checkpoint] = []

    def checkpoint(self, answers_path: Path) -> Checkpoint:
        """``EvaluationSettings.checkpoint``: the one ``evaluate`` and ``benchmark`` use, kept to copy on a stop."""
        from dokimi.commands.arms import pipeline_checkpoint

        made = pipeline_checkpoint(answers_path)
        self._checkpoints.append(made)
        return made

    def watch(self, pipeline: Any) -> None:
        """Note the pipeline's files as they are before it runs: only a file that changes is this run's.
        A file the pipeline does not name (a stand-in for it) is not kept."""
        named = [(kind, attr, f"{SCHEMA_VERSIONS[kind]}.json") for kind, attr in _KEPT]
        for kind, attr, name in [*named, (None, "report_path", REPORT_NAME)]:
            if (path := getattr(pipeline, attr, None)) is not None:
                self._kinds[Path(path)] = (kind, name)
        self._before = {path: _stamp(path) for path in self._kinds}

    def returned(self, results: dict[str, Any]) -> None:
        """What the pipeline returned. The files it wrote are read now, so the run keeps them as the pipeline
        left them, not as another process writing the same output directory may leave them by the copy."""
        self.results = results
        for _, src, _ in self.written():
            with contextlib.suppress(OSError):  # copied from the file at the end, as a stopped run's are
                self._taken[src] = src.read_bytes()

    def copy(self, src: Path, dest: Path) -> None:
        """Copy ``src`` to ``dest``: what it held when the pipeline returned, if it was read then.

        Raises:
            OSError: the copy failed, or the file is another run's: its ``run_id`` is not this process's
                (another run wrote the same path before it was read).
        """
        from dokimi.artifacts import run_id

        data = self._taken.get(src)
        if data is None:
            data = src.read_bytes()
        if (other := _run_id_of(data)) is not None and other != run_id():
            raise OSError(f"{src} holds run {other}'s file, not this run's: another run wrote it")
        dest.write_bytes(data)

    def written(self) -> list[tuple[str | None, Path, Path]]:
        """``(kind, source, destination)`` of each file the run wrote; a checkpoint left by a stop as ``arms``."""
        dest = self.dest
        if dest is None:  # no run directory was opened for it
            return []
        found = [(kind, src, dest / name) for src, (kind, name) in self._kinds.items()
                 if src in self._taken or ((now := _stamp(src)) is not None and now != self._before[src])]
        for made in self._checkpoints:
            with contextlib.suppress(InputError):  # none can be named: nothing was saved there
                src = made.name()
                if _stamp(src) is not None:
                    found.append(("arms", src, dest / PARTIAL_NAME))
        return found


def _run_id_of(data: bytes) -> str | None:
    """The ``run_id`` of an artifact's bytes; None for a file that is not a JSON object with one (a report)."""
    try:
        found = json.loads(data)
    except (ValueError, RecursionError):
        return None
    return found.get("run_id") if isinstance(found, dict) and isinstance(found.get("run_id"), str) else None


def _stamp(path: Path) -> tuple[int, int, int] | None:
    """The file's inode, size and mtime, to tell a rewrite; None when it is not there."""
    try:
        found = os.stat(path)
    except OSError:
        return None
    return found.st_ino, found.st_size, found.st_mtime_ns
