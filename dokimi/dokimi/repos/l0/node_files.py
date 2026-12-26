# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The files a pytest node of a path claim (``tests/{a,b*}.py::test_x``) must be defined in.

This module imports nothing of :mod:`.core`, which reaches :mod:`.adapters`; the scan, its ``ancestors`` and its
``glob_regex`` come as arguments.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Callable

from . import braces
from .glob_claims import below

if TYPE_CHECKING:
    from .core import Scan


def _matches(scan: Scan, file: str, alt: str, ancestors: Callable[[str], list[str]], glob_regex: Callable[[str], re.Pattern[str]]) -> list[str]:
    """Every file the wildcard ``alt`` matches: at the first directory (of ``file`` upward, or after a ``cd``) that has a match, else below any directory."""
    cd = scan.cd_dirs
    pat = posixpath.normpath(braces.starred(re.sub(r"<[^>]+>", "*", alt.lstrip("/"))).rstrip("/"))
    bases = [""] if alt.startswith("/") else ancestors(file) if cd is None else cd
    for pre, rest in [*filter(None, (below(b, pat) for b in bases)), ("", "*/" + pat)]:
        rx = glob_regex(rest)
        if hits := [f for f in sorted(scan.file_set) if f.startswith(pre) and rx.match(f[len(pre):])]:
            return hits
    return []


def node_files(scan: Scan, file: str, alts: list[str], verdicts: Sequence[tuple[str, str] | None],
               ancestors: Callable[[str], list[str]], glob_regex: Callable[[str], re.Pattern[str]]) -> list[str]:
    """The files found for a path claim: by path, by bare name, below a directory the text does not name, or by a wildcard.

    ``verdicts`` is ``resolve_path`` of each of ``alts``, or of the one path when it has no brace (``alts`` is empty).
    """
    hits = [v[1] for v in verdicts if v and v[0] == "ok" and v[1] in scan.file_set]
    for alt, v in zip(alts, verdicts, strict=False):
        if v and v[0].startswith("ok") and any(c in alt for c in "*?<>{"):  # the path claim names one match; the node is read in each
            hits += _matches(scan, file, alt, ancestors, glob_regex)
        elif v and v[0] in ("ok_basename", "ok_suffix"):
            hits += [f for f in scan.by_name.get(posixpath.basename(alt), []) if f in scan.file_set
                     and (v[0] == "ok_basename" or f.endswith("/" + posixpath.normpath(alt.lstrip("/"))))]
    return list(dict.fromkeys(hits))


def check_node(scan: Scan, file: str, line: int, path: str, node: str, verdict: tuple[str, str],
               text: str, ancestors: Callable[[str], list[str]], glob_regex: Callable[[str], re.Pattern[str]]) -> None:
    """A ``pytest_node`` claim for ``path::node``, read in each file the path names (``verdict`` is ``resolve_path`` of ``path`` when it has no brace).

    ``tests/{a,b}.py::test_x`` names the node in each file: every one that is found, by path, by bare name or below a directory the text does
    not name, must define it. With no brace, or past the cap (each brace read as ``*``), the one path is read: its wildcard or placeholder in
    each file that matches. A path with no brace stands for one of the files it matches (a bare name, a wildcard, a placeholder), so one that
    defines the node is enough; each alternative of a brace must define it.
    """
    alts = braces.expand(braces.without_blanks(path))
    vs = [verdict] if alts is None else [scan.resolve_path(file, a, alt=True) for a in alts]
    if hits := node_files(scan, file, [path] if alts is None else alts, vs, ancestors, glob_regex):
        scan.add(file, line, "pytest_node", f"{path}::{node}", *braces.defined_in(hits, scan.text, node, any_file=alts is None and not braces.over_cap(path)), text)
