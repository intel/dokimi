# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Which survivors of ``mutate_changed.py`` fail the run: every path (``--fail-on-survivor``) or those a paths file names (``--gate-paths``, #1962).

The paths file holds one path a line, relative to the package directory ``dokimi/dokimi/``; a line starting
with ``#`` and a blank line are skipped. A directory (``eval/``, with or without its closing slash) matches the
files under it by path component, a file (``exit_codes.py``) matches that file only. Every entry must name a
file or a directory of the package, written with ``/`` (a backslash or a drive letter is refused), and a file with no entry is refused, so a typo cannot turn the gate off.
"""

from __future__ import annotations

from pathlib import Path, PureWindowsPath

PKG = "dokimi/dokimi/"


class GateError(ValueError):
    """The paths file cannot be used; the message names the file, and the line and entry when one is at fault."""


def _normalized(entry: str, package: Path) -> str:
    """The entry as the matcher keeps it (a directory ends with ``/``); ``GateError`` with the reason it is refused."""
    name = entry[:-1] if entry.endswith("/") else entry
    parts = name.split("/")
    if entry.startswith("/") or PureWindowsPath(entry).drive:
        raise GateError("is an absolute path")
    if "\\" in entry:
        raise GateError("has a backslash; write the path with '/'")
    if ".." in parts:
        raise GateError("has a '..' component")
    if "" in parts or "." in parts:
        raise GateError("is not a plain relative path")
    target = package / name
    if entry.endswith("/") and not target.is_dir():
        raise GateError("is not a directory of the package")
    if not target.exists():
        raise GateError("names no file or directory of the package")
    return name + "/" if target.is_dir() else name


def load_paths(paths_file: str, package: Path) -> list[str]:
    """The entries of ``paths_file``, directories with a closing slash; ``GateError`` when it or an entry is unusable."""
    try:
        text = Path(paths_file).read_text(encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        raise GateError(f"{paths_file}: is not UTF-8") from None
    except OSError:
        raise GateError(f"{paths_file}: is not a readable file") from None
    out: list[str] = []
    for number, line in enumerate(text.splitlines(), 1):
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        try:
            out.append(_normalized(entry, package))
        except GateError as e:
            raise GateError(f"{paths_file}: line {number}: {entry!r} {e}") from None
    if not out:
        raise GateError(f"{paths_file}: names no path, so it would gate nothing")
    return out


def make_gate(fail_all: bool, paths_file: str | None, package: Path) -> dict | None:
    """The gate of a run: ``None`` with no option, else ``{"mode": "all" | "scoped", "paths_file", "paths"}``."""
    if not fail_all and paths_file is None:
        return None
    paths = load_paths(paths_file, package) if paths_file is not None else None
    return {"mode": "all" if fail_all else "scoped", "paths_file": paths_file, "paths": paths}


def is_gated(gate: dict | None, path: str) -> bool:
    """Whether an unwaived survivor at repo-relative ``path`` fails the run."""
    if gate is None:
        return False
    if gate["mode"] == "all":
        return True
    rel = path[len(PKG):] if path.startswith(PKG) else None
    return rel is not None and any(rel == p or (p.endswith("/") and rel.startswith(p)) for p in gate["paths"])
