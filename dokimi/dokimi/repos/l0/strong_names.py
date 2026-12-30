# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A file name in bold at the head of a list item (``- **build.sh** - the build script``).

It is read as a path span, as a code span would be: the list convention of an AGENTS.md that lists its files.
The checkbox of a task-list item may come before it (``- [ ] **build.sh**``), and the item may be in a block quote.
A bold label (``**Linux:**``), a question (``**src/setup.py?**``), a name with a space other than one beside a delimiter of a brace (``**build.{sh, bat}**``), a slash pair without a file suffix (``**CI/CD**``, ``**I/O**``) and a
bold span anywhere else in an item are no claim.
"""

from __future__ import annotations

import re
from collections.abc import Container
from typing import TYPE_CHECKING

from . import braces, declined
from .config_paths import config_fail

if TYPE_CHECKING:
    from .core import Scan

_MARKER = r"(?:[-*+]|\d{1,9}[.)]) {1,4}"  # five spaces or more after a marker put the content in indented code
# a marker per item the line opens, a block quote's `>` between two of them, and the checkbox of a task-list item after the last
_HEAD = re.compile(rf"^ *{_MARKER}(?:(?:> {{0,4}})*{_MARKER})*(?:\[[ xX]\] +)?\*\*([^*]+)\*\*")
_SUFFIX = re.compile(r"\.[A-Za-z{]")  # a dot and a letter: `build.sh`, `build.{sh,bat}`, not the `.12` of `3.11/3.12`


def _is_file_name(name: str) -> bool:
    """Whether a path-shaped bold ``name`` ends in a directory slash or in a file with a suffix, which ``CI/CD``, ``I/O`` and ``3.11/3.12`` lack."""
    return name.endswith("/") or _SUFFIX.search(name.rsplit("/", 1)[-1]) is not None


def head(line: str, root_files: Container[str]) -> str | None:
    """The bold name at the head of the list item that opens on ``line`` (tabs expanded, without the markers of the block quotes it is in), when it is a path with a suffix or a trailing ``/``, or is one of ``root_files``."""
    m = _HEAD.match(line)
    return m[1] if m and (not m[1].endswith("?") and braces.pathlike(m[1]) and _is_file_name(m[1]) or m[1] in root_files) else None


def path_claim(scan: Scan, file: str, line: int, span: str, ctx: str, under: str | None, near: tuple[str, ...]) -> None:
    """The ``path`` claim of a span that has the shape of a path (a code span or a bold name), with its ``match`` or ``matches``."""
    r = scan.resolve_path(file, span, prose=True, under=under, near=near)
    if r is None:
        declined.action(scan, file, line, "path", span, ctx)
    if r:
        # mutation-ok[drop-clause]: config_fail returns r itself when it makes no fail, so `or r` only types the result as not None
        r = config_fail(span, r, scan.exists) or r
        scan.add(file, line, "path", span, r[0], r[1], ctx, **scan.resolved_to(r[0], span))
