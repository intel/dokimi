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

if TYPE_CHECKING:
    from .core import Scan


def _matches(scan: Scan, file: str, alt: str, ancestors: Callable[[str], list[str]], glob_regex: Callable[[str], re.Pattern[str]]) -> list[str]:
    """Every file the wildcard ``alt`` matches: at the first directory (of ``file`` upward, or after a ``cd``) that has a match, else below any directory."""
    cd = scan.cd_dirs
    pat = posixpath.normpath(braces.starred(re.sub(r"<[^>]+>", "*", alt.lstrip("/"))).rstrip("/"))
    bases = [""] if alt.startswith("/") else ancestors(file) if cd is None else cd
    for rx in [glob_regex(posixpath.normpath(posixpath.join(b, pat))) for b in bases] + [glob_regex("*/" + pat)]:
        if hits := [f for f in sorted(scan.file_set) if rx.match(f)]:
            return hits
    return []


def node_files(scan: Scan, file: str, alts: list[str], verdicts: Sequence[tuple[str, str] | None],
               ancestors: Callable[[str], list[str]], glob_regex: Callable[[str], re.Pattern[str]]) -> list[str]:
    """The files found for a path claim: by path, by bare name, below a directory the text does not name, or by a wildcard.

    ``verdicts`` is ``resolve_path`` of each of ``alts``, or of the one path when it has no brace (``alts`` is empty).
    """
    hits = [v[1] for v in verdicts if v and v[0] == "ok" and v[1] in scan.file_set]
    for alt, v in zip(alts, verdicts, strict=False):
        if v and v[0].startswith("ok") and any(c in alt for c in "*?<>{"):  # `_glob` names one match; the node is read in each
            hits += _matches(scan, file, alt, ancestors, glob_regex)
        elif v and v[0] in ("ok_basename", "ok_suffix"):
            hits += [f for f in scan.by_name.get(posixpath.basename(alt), []) if f in scan.file_set
                     and (v[0] == "ok_basename" or f.endswith("/" + posixpath.normpath(alt.lstrip("/"))))]
    return list(dict.fromkeys(hits))
