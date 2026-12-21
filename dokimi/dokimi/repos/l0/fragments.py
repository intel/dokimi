# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The changelog fragment directories a root config declares (#2112), which a release empties.

``[tool.towncrier]`` ``directory`` of the root ``pyproject.toml`` or ``towncrier.toml``, and ``[tool.scriv]``
``fragment_directory`` of the root ``pyproject.toml``. No tool's default is guessed: a table with no such key, a value
that is not a string, or a file that is not TOML (or is nested too deep to parse) declares no directory. A fragment is
a file directly in the directory, other than a README (``README`` or ``README.*``, any case) and the template the
config names (towncrier ``template``, scriv ``new_fragment_template`` when it is a ``file:`` path).
"""

from __future__ import annotations

import posixpath
import tomllib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from ..source import SourceError
from .dependencies import PYPROJECT

TOWNCRIER = "towncrier.toml"
# (file, tool, the directory key, the template key)
_KEYS = ((PYPROJECT, "towncrier", "directory", "template"), (TOWNCRIER, "towncrier", "directory", "template"),
         (PYPROJECT, "scriv", "fragment_directory", "new_fragment_template"))


@dataclass(frozen=True)
class FragmentDir:
    directory: str  # a tree path, no trailing slash
    source: str  # the file and key that declare it: `pyproject.toml [tool.towncrier] directory`
    templates: frozenset[str] = frozenset()  # the tree paths the template setting may name

    def holds(self, path: str) -> bool:
        """Whether ``path`` is a fragment of this directory."""
        parent, _, name = path.rpartition("/")
        readme = name.lower() == "readme" or name.lower().startswith("readme.")
        return parent == self.directory and bool(name) and not readme and path not in self.templates

    def note(self) -> str:
        return f"a changelog fragment of {self.directory}/ ({self.source}), which a release deletes"


def is_fragment(path: str, dirs: Iterable[FragmentDir]) -> bool:
    return any(d.holds(path) for d in dirs)


def fragment_note(dirs: tuple[FragmentDir, ...]) -> Callable[[str], str | None]:
    """The note of a path that is a fragment of one of ``dirs``, None for any other path."""
    return lambda path: next((d.note() for d in dirs if d.holds(path)), None)


def _data(text: str) -> dict[str, Any]:
    try:
        data = tomllib.loads(text)
    except (ValueError, RecursionError):  # TOMLDecodeError or a number past the digit limit; a deep nesting
        return {}
    return data


def _tool(data: dict[str, Any], tool: str) -> dict[str, Any]:
    tools = data.get("tool")
    table = tools.get(tool) if isinstance(tools, dict) else None
    return table if isinstance(table, dict) else {}


def _directory(value: Any) -> str | None:
    """``value`` as a tree path; None for one that is not a string or leaves the tree (``..``, an absolute path).
    The root (``.``) is kept and holds no fragment, since no tree path has ``.`` as its parent."""
    if not isinstance(value, str):
        return None
    path = posixpath.normpath(value.replace("\\", "/"))
    return None if path.startswith(("/", "../")) or path == ".." else path


def _templates(tool: str, value: Any, directory: str, table: dict[str, Any]) -> frozenset[str]:
    """The tree paths the template setting may name: towncrier's is a path from the root (``pkg:name`` is a resource);
    scriv's ``file: name`` is looked up in the fragment directory first, then from the root."""
    if not isinstance(value, str):
        return frozenset()
    if tool == "towncrier":
        return frozenset() if ":" in value else frozenset({posixpath.normpath(value.replace("\\", "/"))})
    if not value.startswith("file:"):
        return frozenset()
    name = value.partition(":")[2].strip().replace("\\", "/")  # tree paths use `/`
    if isinstance(table.get("format"), str):
        name = name.replace("${config:format}", table["format"])
    paths = {posixpath.normpath(name)}
    if not name.startswith(("./", "../")):
        paths.add(posixpath.normpath(f"{directory}/{name}"))
    return frozenset(paths)


def fragment_dirs(tree: Any) -> tuple[FragmentDir, ...]:
    """The fragment directories the root configs of ``tree`` declare, in the order of :data:`_KEYS`.

    Declarations of one directory share their templates: a template one tool names is no fragment for the other."""
    listed = set(tree.files())
    texts: dict[str, dict[str, Any]] = {}
    found: list[tuple[str, str, frozenset[str]]] = []
    for file, tool, key, template in _KEYS:
        if file not in texts:
            texts[file] = _data(_read(tree, file)) if file in listed else {}
        table = _tool(texts[file], tool)
        directory = _directory(table.get(key))
        if directory is not None:
            found.append((directory, f"{file} [tool.{tool}] {key}", _templates(tool, table.get(template), directory, table)))
    shared: dict[str, frozenset[str]] = {}
    for directory, _, templates in found:
        shared[directory] = shared.get(directory, frozenset()) | templates
    return tuple(FragmentDir(directory, source, shared[directory]) for directory, source, _ in found)


def _read(tree: Any, path: str) -> str:
    try:
        return str(tree.read_text(path))
    except (OSError, UnicodeDecodeError, SourceError, RuntimeError):  # as load_config: an unreadable file declares nothing
        return ""
