# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A path claim with a wildcard: which files of the tree it names, and its verdict (docs/repo-evaluation-contract.md, section 8).

:mod:`.core` imports this module, which imports ``core`` for type checking only.
"""

from __future__ import annotations

import posixpath
import re
from typing import TYPE_CHECKING

from . import bare_names, braces
from .dependencies import noted
from .gitignore import literal_dir

if TYPE_CHECKING:
    from .core import Scan


def glob_regex(pat: str) -> re.Pattern[str]:
    """``**/`` spans zero or more directories; ``*`` may also cross ``/``, since guidance writes ``tests/*.py`` loosely."""
    out, i = [], 0
    while i < len(pat):
        if pat.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pat[i] == "*":
            out.append(".*")
            i += 2 if pat.startswith("**", i) else 1
        elif pat[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pat[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


_FILLS = ("x", "dokimi-probe")  # what a `*` becomes in a probe of the files a glob names


def _fill(pat: str, fill: str) -> str:
    """``pat`` with its wildcards filled in: ``**/`` as nothing, ``*`` as ``fill``, ``?`` as its first letter."""
    return re.sub(r"\?", fill[0], re.sub(r"\*+", fill, pat.replace("**/", "")))


def below(base: str, pat: str) -> tuple[str, str] | None:
    """The literal prefix and the glob below it for ``pat`` read in the directory ``base`` (``""``: the root), whose own name may hold a ``?`` or ``*``.

    A leading ``..`` of ``pat`` comes off ``base`` (``../inc/*.h`` in ``src/pkg``: ``src/``, ``inc/*.h``); None when it leaves the tree."""
    while pat == ".." or pat.startswith("../"):
        if not base:
            return None
        base, pat = posixpath.dirname(base), pat[3:] or "."
    return base and base + "/", pat


def matches(scan: Scan, rx: re.Pattern[str], is_dir: bool, pre: str = "") -> list[str]:
    """The paths below ``pre`` whose rest ``rx`` matches, in path order; only the directories (or links to one) if ``is_dir``."""
    return [x for x in scan._every() if x.startswith(pre) and rx.match(x[len(pre):]) and (not is_dir or scan._is_dir(x))]


def anywhere(scan: Scan, rel: str) -> list[str]:
    """Every tree path the glob ``rel`` names below any directory (a ``rel`` with no ``/``: by its name alone), where ``--baseline`` looks for a moved file.

    Only the directories (or links to one) if ``rel`` ends in ``/``, as in :func:`matches`."""
    pat = posixpath.normpath(rel)
    deep = "/" in pat
    rx = glob_regex("**/" + pat if deep else pat)
    return [x for x in scan._every() if rx.match(x if deep else posixpath.basename(x)) and (not rel.endswith("/") or scan._is_dir(x))]


def verdict(scan: Scan, bases: list[str], rel: str, file: str, near: tuple[str, ...]) -> tuple[str, str]:
    """A glob is judged like the plain path it generalises (see :meth:`.Scan.resolve_path`); a glob of a name alone in ``file`` like a bare name.

    An ``ok`` glob names its first match in path order, as a shell passes it first; one found below a directory the text
    does not name, the match nearest the claim (:func:`.bare_names.nearest`)."""
    template = re.search(r"<[^>]+>|\{[^},]*\}", rel) is not None  # `<run>`: a name to fill in, maybe no instance yet
    pat = posixpath.normpath(braces.starred(re.sub(r"<[^>]+>", "*", rel)).rstrip("/"))
    is_dir = rel.endswith("/")
    for b in bases:
        if (at := below(b, pat)) and (hits := matches(scan, glob_regex(at[1]), is_dir, at[0])):
            scan.glob_hit, scan.glob_files = hits[0], hits
            return "ok", f"glob {posixpath.normpath(posixpath.join(b, pat))} -> e.g. {hits[0]}"
    parent = posixpath.dirname(pat)
    if parent and not template and not any(c in parent for c in "*?["):  # a literal parent directory
        if found := _in_parent(scan, bases, pat, is_dir):
            return found
    if parent:
        if hits := bare_names.nearest(scan, matches(scan, glob_regex("*/" + pat), is_dir), file, near):
            scan.glob_hit, scan.glob_files = hits[0], bare_names.as_near(scan, hits, file, near)
            return "ok_suffix", f"below a directory the text does not name; {len(hits)} match(es), e.g. {hits[0]}"
    elif bare := _bare(scan, pat, is_dir, file, near):
        return bare
    return _nowhere(scan, bases, pat, is_dir)


def _nowhere(scan: Scan, bases: list[str], pat: str, is_dir: bool) -> tuple[str, str]:
    """``unresolved`` for a glob that matches nothing, with the ``.gitignore`` or build rule or the declared dependency that explains it."""
    prefix_ok: dict[str, bool] = {}  # each probe: the literal directory prefix exists at the base it was made for
    for b in bases:
        ok = scan._dir_or_root(posixpath.normpath(posixpath.join(b, literal_dir(pat))))
        for p in scan._probes(at[1], at[0]) if (at := below(b, pat)) else ():
            # mutation-ok[drop-clause]: two bases make the same probe only from one directory prefix, so `ok` agrees
            prefix_ok[p] = prefix_ok.get(p, False) or ok
    why = f"glob {pat} matches nothing in the tree; a build may create it"
    return noted(scan, pat, [posixpath.normpath(posixpath.join(b, pat)) for b in bases], why, scan._missing(list(prefix_ok), is_dir, why, "unresolved", prefix_ok))


def _in_parent(scan: Scan, bases: list[str], pat: str, is_dir: bool) -> tuple[str, str] | None:
    """``fail`` for a glob no base matches whose literal parent is a directory at a base, or a link to one (``unresolved`` for a changelog fragment, :meth:`.Scan._missing`).

    Through a link (``owner -> src/pkg``) the glob is matched in the directory it names first, as a
    checkout lists it, and is ``ok`` with the match named below the link (``owner/x``).
    """
    name = posixpath.basename(pat)
    failed = None  # the first base's verdict, kept until every base has been tried for a match through a link
    for b in bases:
        d, full = (posixpath.normpath(posixpath.join(b, p)) for p in (posixpath.dirname(pat), pat))
        real = scan._dir_of(d)
        if real is None:
            continue
        if real != d:  # a checkout lists `real` under `d`
            rx, pre = glob_regex(name), "" if real in ("", ".") else real + "/"  # `real` is literal, no glob
            if hits := matches(scan, rx, is_dir, pre):
                scan.glob_files = [posixpath.join(d, posixpath.relpath(h, real)) for h in hits]
                scan.glob_hit = scan.glob_files[0]
                return "ok", f"glob {full} -> e.g. {scan.glob_hit}"
        probes = [posixpath.normpath(posixpath.join(p, n)) for p in (d, real) for n in scan._probes(name)]  # only the name is filled
        failed = failed or scan._missing(probes, is_dir, f"{d}/ exists but nothing in it matches {name}", written=[full, posixpath.join(real, name)])
    return failed


def _bare(scan: Scan, pat: str, is_dir: bool, file: str, near: tuple[str, ...]) -> tuple[str, str] | None:
    """``ok_basename`` for a glob of a name alone (``type_dispatch*.hpp``) that names some file or directory (a directory if ``is_dir``), naming the match nearest ``file`` (:func:`.bare_names.nearest`)."""
    rx = glob_regex(pat)
    if not (hits := bare_names.nearest(scan, [x for n in sorted(n for n in scan.by_name if rx.match(n)) for x in scan.by_name[n] if not is_dir or scan._is_dir(x)], file, near)):
        return None
    scan.glob_hit, scan.glob_files = hits[0], bare_names.as_near(scan, hits, file, near)
    dirs = len({posixpath.dirname(x) for x in hits})
    return "ok_basename", f"bare glob; {len(hits)} match(es) in {dirs} director{'y' if dirs == 1 else 'ies'}, e.g. {hits[0]}"
