# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The digest of one entry a repo config subject walks: a file by its content and executable bit, a link by
its target text. ``repo_config._digest_files`` digests each entry with these. :func:`listed_entries` lists the entries
a digest of a tree walks; :func:`children_matching`, :func:`children_holding` and :func:`pack_files` list one directory."""

import errno
import fnmatch
import hashlib
import os
import stat
from pathlib import Path
from typing import Callable, Mapping

from dokimi.digest import file_digest, link_text, tracked_modes, walk_entries


def listed_entries(root: Path, drop: Callable[[Path], bool] | None = None) -> list[Path]:
    """Every entry under ``root``, as :func:`dokimi.digest.walk_entries` lists them with ``os.scandir`` (directories
    included, a symlink as itself and not followed), in no set order; a directory that cannot be listed raises its
    OSError at once, where ``root.rglob("*")`` would skip it. An entry ``drop`` names is left out and, when a directory,
    not listed, so it cannot raise."""
    return walk_entries(root, (), drop=drop)


def children_matching(directory: Path, pattern: str) -> list[Path]:
    """The entries directly in ``directory`` whose name ``pattern`` matches, sorted: ``directory.glob(pattern)`` for a
    single ``*`` pattern, except that a directory that cannot be listed raises its OSError where ``glob`` gives nothing.
    A directory that is missing, or is not a directory, has no entries."""
    try:
        with os.scandir(directory) as it:
            names = [entry.name for entry in it]
    except (FileNotFoundError, NotADirectoryError):
        return []
    return sorted(directory / name for name in names if fnmatch.fnmatch(name, pattern))


def pack_files(directory: Path, filename: str) -> list[Path]:
    """``directory/<child>/filename`` for each child that holds the file, sorted: ``directory.glob("*/" + filename)``
    where a directory that cannot be listed raises its OSError. A child is only searched, never listed, so a child that
    can be searched but not listed still has its file found. A child that cannot be searched raises its OSError on every
    Python: ``Path.is_file`` returns False for it on 3.14, so the file is stat-ed here."""
    return [path for path in (child / filename for child in children_matching(directory, "*")) if _is_regular(path)]


def children_holding(directory: Path, pattern: str, filename: str,
                     checked: Callable[[str], bool] | None = None) -> list[Path]:
    """``directory/<child>/filename`` for each child whose name ``pattern`` matches and that holds ``filename`` as any
    kind of entry, sorted: ``directory.glob(pattern + "/" + filename)`` where a directory that cannot be listed, or a
    child that cannot be searched, raises its OSError. An absent ``filename`` or a child that is no directory is no hit.
    A child whose name ``checked`` rejects is one the caller does not use: when it cannot be searched it is no hit."""
    hits = []
    for path in (child / filename for child in children_matching(directory, pattern)):
        try:
            path.lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as exc:
            if exc.errno == errno.ELOOP or (checked is not None and not checked(path.parent.name)):
                continue
            raise
        hits.append(path)
    return hits


def unlistable_message(directory: Path, exc: OSError) -> str:
    """``cannot list <where>: <reason>`` for an OSError raised while listing ``directory``'s children: ``where`` is
    ``directory`` when it is the one that failed, else the child ``exc`` names (one that cannot be searched)."""
    named = directory
    if exc.filename is not None and Path(os.fsdecode(exc.filename)) != directory:
        named = Path(os.fsdecode(exc.filename)).parent
    return f"cannot list {named}: {exc.strerror or exc}"


def _is_regular(path: Path) -> bool:
    """True when ``path`` is a regular file (a link is followed); an absent path, a parent that is no directory or a
    link loop is not, and any other OSError (a parent that cannot be searched) is raised."""
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return False
        raise


def target_digest(target: Path, root_real: Path, modes: Mapping[str, bool] | None, holds: Mapping[Path, bytes]) -> str:
    """One walked entry's digest, as tree_digest gives a root of that kind: a file by its content and executable bit, a
    link by its target text, and nothing there by the digest of nothing."""
    if target.is_symlink():
        return hashlib.sha256(b"L .\0" + os.fsencode(link_text(target, target)) + b"\0").hexdigest()
    if not target.is_file():
        return hashlib.sha256().hexdigest()
    return file_digest(holds[target], exec_bit(target, root_real, modes))


def exec_bit(target: Path, root_real: Path, modes: Mapping[str, bool] | None) -> bool:
    """A file's executable bit as its digest holds it: the index's (read by the caller; git is asked for this one file
    when it was not read), else the disk bit of a file the index does not hold."""
    tracked = file_modes(target, root_real, modes)
    if tracked is None:
        tracked = tracked_modes(target.parent, target.name)
    if target.name in tracked:
        return tracked[target.name]
    return bool(os.lstat(target).st_mode & stat.S_IXUSR)


def file_modes(target: Path, root_real: Path, modes: Mapping[str, bool] | None) -> dict[str, bool] | None:
    """The index's executable bit for one file, keyed as tree_digest keys a file it digests by itself. None when the
    index was not read (tree_digest then asks git). A file the index does not hold (untracked, outside the repository)
    gives no bit and digests by its disk bit, as tree_digest does for an untracked file; asking git for each one is
    the per-file process this avoids."""
    if modes is None:
        return None
    try:
        key = target.relative_to(root_real).as_posix()
    except ValueError:
        return {}
    if key in modes:
        return {target.name: modes[key]}
    # the outer index does not hold a file of a nested checkout: its own repository records the bit, so git is asked
    return None if in_nested_repo(target, root_real) else {}


def in_nested_repo(target: Path, root_real: Path) -> bool:
    """True when a directory between ``target`` and the repository root holds a ``.git`` of its own."""
    for parent in target.parents:
        if parent == root_real or not parent.is_relative_to(root_real):
            return False
        if (parent / ".git").exists():
            return True
    return False
