# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A glob of a directory tree that raises for a directory it cannot list, for the graders that run in the container.

``Path.glob`` gives nothing for a directory without list permission, so the artifact or the oracle files under it would
read as absent. ``dokimi.digest_entries`` does this on the host, but ``dokimi`` is not importable under ``python3 -I``:
standard library only, Python 3.8.
"""

from __future__ import annotations

import fnmatch
import os
import sys
from pathlib import Path, PurePosixPath


_GLOB_FINAL_STARS_FILES = sys.version_info >= (3, 13)


def _is_dir(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        return False


def _entries(directory: Path) -> list[tuple[str, bool]]:
    """The names in ``directory``, each with whether it is a directory as the listing gives the kind where the filesystem supplies it."""
    try:
        with os.scandir(directory) as it:
            return [(entry.name, _is_dir(entry)) for entry in it]
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError as exc:
        raise OSError(exc.errno, f"cannot list {directory}: {exc.strerror}") from None


def _directories(base: Path) -> list[Path]:
    """``base`` and the directories under it, a link to a directory not followed (``**``)."""
    found, todo = [], [base] if base.is_dir() else []
    while todo:
        found.append(todo.pop())
        todo += [found[-1] / name for name, is_dir in _entries(found[-1]) if is_dir]
    return found


def matches(root: Path, pattern: str) -> list[Path]:
    """``sorted(root.glob(pattern))``, except that a directory the pattern lists and cannot be listed raises an
    ``OSError`` (``cannot list <dir>: <reason>``). A literal part is looked up, not listed: a directory that can be
    searched but not listed still gives its file. A missing ``root`` has no match. A final ``**`` matches the directories,
    and on Python 3.13 and later the files and links under them too, as ``glob`` does. A pattern that ends in ``/`` matches directories only."""
    found: set[Path] = set()
    todo = [(Path(root), PurePosixPath(pattern).parts)]
    while todo:
        base, parts = todo.pop()
        if not parts:
            if os.path.lexists(base):
                found.add(base)
        elif parts[0] == "**":
            directories = _directories(base)
            todo += [(d, parts[1:]) for d in directories]
            if len(parts) == 1 and _GLOB_FINAL_STARS_FILES and not pattern.endswith("/"):
                todo += [(d / name, ()) for d in directories for name, _ in _entries(d)]
        elif any(c in parts[0] for c in "*?["):
            todo += [(base / name, parts[1:]) for name, _ in _entries(base) if fnmatch.fnmatchcase(name, parts[0])]
        else:
            todo.append((base / parts[0], parts[1:]))
    return sorted(p for p in found if p.is_dir()) if pattern.endswith("/") else sorted(found)
