# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``tasks run``, ``agent run`` and ``explore run`` in a run directory (#94 R2, R-14; docs/run-directories.md).

With ``--out-dir DIR`` the run directory is ``DIR`` (:func:`dokimi.runs.rundir.open_run`): it holds
``run.json``, the plan (:mod:`dokimi.runs.harness_plan`), a ``result.v1`` status per cell as it ends, and the
files the leaf writes there today (each cell's own directory, its JSON artifact and report), its artifact
listed in ``run.json``. ``--out`` and ``--out-md`` get copies once the run has ended. :func:`checked_dir` checks
the directory and the copies before any cell runs.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from dokimi.files import InputError

if TYPE_CHECKING:
    from dokimi.runs.rundir import RunDir

#: The files a run directory keeps of its own, whatever the leaf.
_RUN_FILES = ("run.json", "plan.v1.json", "result.v1.json")


def checked_dir(out_dir: str | Path, copies: list[tuple[str, str | Path | None]]) -> Path:
    """The run directory ``out_dir``, checked before any cell runs and making nothing: a directory that holds
    files or cannot be made, and a copy (``(flag, path)``, ``None`` not given) that is in a run directory, would
    hold this one or cannot be written, are an :class:`InputError` (exit 2), as ``arms run`` refuses them."""
    from dokimi.commands.arms_rundir import _refuse_unwritable, checked_home
    from dokimi.runs.rundir import refuse_copies

    home = checked_home(None, str(out_dir))
    refuse_copies(home, copies)
    for _flag, path in copies:
        if path is not None:
            _refuse_unwritable(Path(path))
    return home


def refuse_own_names(home: Path, kind: str, names: Iterable[str], own: tuple[str, ...]) -> None:
    """Refuse a ``kind`` (a task) whose directory in the run directory ``home`` would be one of the run's own files
    (``run.json``, the plan, the result, the leaf's ``own`` files): one would replace the other. A name is its
    directory's path, so its first part is what lands beside them (``run.json/child`` too). Names are compared
    case-folded, as a Windows or macOS file system finds them: ``Run.json`` is ``run.json`` there. A name that
    is not a directory below ``home`` once its ``..`` parts are resolved (``child/../run.json``, ``..``, an
    absolute path) is refused too: its files would land outside the cells' own directories."""
    names = list(names)
    outside = sorted({name for name in names if _first_part(name) in ("", ".", "..")})
    if outside:
        raise InputError(f"{kind} {', '.join(outside)}: its directory would not be below run directory {home}; "
                         "rename it (docs/run-directories.md)")
    reserved = {name.casefold() for name in (*_RUN_FILES, *own)}
    taken = sorted({name for name in names if _first_part(name).casefold() in reserved})
    if taken:
        raise InputError(f"{kind} {', '.join(taken)}: its directory in run directory {home} would be a file of the "
                         "run's own; rename it (docs/run-directories.md)")


def _first_part(name: str) -> str:
    """The first part of the path ``name`` with its ``..`` parts resolved, as this system splits it (``.`` parts
    skipped); ``""`` for an absolute path."""
    if Path(name).is_absolute() or Path(name).drive:
        return ""
    return next(iter(Path(os.path.normpath(name)).parts), ".")


def refuse_in_a_run(flag: str, path: str | Path) -> None:
    """Refuse a directory ``path`` that a command writes as before, outside a run directory (``tasks run --resume``'s
    journal), when it holds a ``run.json`` or is inside a directory that does: a run never writes into another
    run's directory.

    Raises:
        InputError: such a directory, or one that cannot be resolved.
    """
    from dokimi.runs.rundir import RUN_FILE

    try:
        real = Path(path).resolve()
        inside = any((d / RUN_FILE).exists() for d in (real, *real.parents))
    except (OSError, RuntimeError) as exc:  # a symlink loop raises RuntimeError before Python 3.13
        raise InputError(f"cannot resolve {flag} {path}: {exc}") from exc
    if inside:
        raise InputError(f"{flag} {path} is in a run directory, which belongs to the run that made it: give a "
                         "directory outside every run directory (docs/run-directories.md)")


def refuse_outputs_in_a_run(out_dir: str | Path | None, copies: list[tuple[str, str | Path | None]]) -> None:
    """Without a run directory: refuse the output directory the command writes by default (``out_dir``, ``None``:
    one given and checked already) and the ``copies`` (``(flag, path)``) in a run directory, which they would
    overwrite (:func:`refuse_in_a_run`)."""
    if out_dir is not None:
        refuse_in_a_run("the output directory", out_dir)
    for flag, path in copies:
        if path is not None:
            refuse_in_a_run(flag, path)


def open_dir(home: Path) -> RunDir:
    """Open the run directory :func:`checked_dir` checked."""
    from dokimi.runs.rundir import open_run
    from dokimi.runs.scan import runs_root

    return open_run(runs_root().path, out_dir=home)


def copy_out(src: Path, dst: str | Path | None) -> None:
    """Copy a file of the ended run to ``dst`` (``None``: no copy), as ``arms run`` copies its comparison; an
    :class:`InputError` (exit 2) names a ``dst`` that cannot be written, and the run stays recorded."""
    from dokimi.commands.arms_rundir import _copy

    _copy(src, None if dst is None else Path(dst))
