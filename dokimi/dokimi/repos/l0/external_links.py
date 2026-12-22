# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``http(s)`` links of the scanned files, for ``repo scan --online`` (#2109).

``Scan.check_link`` gives no claim for a link to another site, so these links are read here, apart from it: the
inline links and reference definitions of :func:`~dokimi.repos.l0.markdown.split` (a link in code, in an
autolink or in raw HTML is not one), without a link into the repository itself, which has a claim of its own.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Iterable
from html.entities import html5
from typing import Any

from .core import Scan
from . import own_repo
from .markdown import split
from .references import links_outside_text, read_references

# A backslash escape of ASCII punctuation or a character reference, as CommonMark reads a destination, in one pass.
_DECODE_RE = re.compile(r"\\([!-/:-@\[-`{-~])|&(#[xX][0-9a-fA-F]{1,6}|#[0-9]{1,7}|[A-Za-z][A-Za-z0-9]{1,31});")
_SSH_SLUG = re.compile(r"(?:ssh://)?git@github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?", re.IGNORECASE)

Link = tuple[str, int, str]  # (file, line, target as written)
Probe = Callable[[list[Link]], dict[str, Any]]


def external_links(scan: Scan, files: Iterable[str]) -> list[Link]:
    """The link targets of ``files`` in file and line order, each as written (the probe keeps the ``http(s)`` ones, after
    decoding their escapes and character references); a target written as ``http(s)://`` that the scan checked
    as a link into this repository (it has a ``link`` claim) or to any page of the repository named by
    ``source.url`` (an issue, a pull request, the wiki: a private one answers 404 to a request with no credentials)
    is left out, whether ``source.url`` is written as an ``https`` URL (with or without ``.git``), ``git@github.com:``
    or ``ssh://``, and whatever escapes or character references the link has (``my\\_repo``, ``my&#95;repo``).
    A target whose scheme is escaped (``https\\://x``) is no such link: the scan reads it as a path."""
    # mutation-ok[drop-clause]: a code span that holds a URL gives no claim, so no other kind has a target as its text
    own = {(c.file, c.line, c.claim) for c in scan.claims if c.kind == "link" and scan.own_link(c.claim.strip("<>"))}
    slug = own_repo.patterns(scan.repo_url)[0] or _ssh_slug(scan.repo_url)
    page = re.compile(rf"<?https?://(?:www\.)?github\.com/{re.escape(slug)}(?:\.git)?(?:[/?#>]|$)", re.IGNORECASE) if slug else None
    return [(f, n, target) for f in files for n, target, _ in _links(scan.text(f))
            if (f, n, target) not in own and not (page and page.match(_DECODE_RE.sub(_decoded, target)))]


def _links(text: str) -> list[tuple[int, str, str]]:
    """The links of ``text`` as the scan reads them: the parentheses after a defined reference are text, not a link."""
    return links_outside_text(split(text).links, read_references(text).literal)


def _decoded(match: re.Match[str]) -> str:
    """The character of an escape or a character reference; an unknown name stays as written."""
    text = match.group()
    return match.group(1) or (html.unescape(text) if text[1] == "#" or text[1:] in html5 else text)


def _ssh_slug(repo_url: str | None) -> str | None:
    """The lower-cased ``owner/name`` of a ``git@github.com:owner/name.git`` or ``ssh://git@github.com/owner/name`` URL."""
    match = _SSH_SLUG.fullmatch((repo_url or "").rstrip("/"))
    return match.group(1).lower() if match else None
