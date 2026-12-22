# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``http(s)`` links of the scanned files, for ``repo scan --online`` (#2109).

``Scan.check_link`` gives no claim for a link to another site, so these links are read here, apart from it: the
inline links and reference definitions of :func:`~dokimi.repos.l0.markdown.split` (a link in a code span or a
fence is not one), without a link into the repository itself, which has a claim of its own.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from typing import Any

from .core import Scan
from . import own_repo
from .markdown import split

_HTTP_RE = re.compile(r"<?https?://", re.IGNORECASE)

Link = tuple[str, int, str]  # (file, line, target as written)
Probe = Callable[[list[Link]], dict[str, Any]]


def external_links(scan: Scan, files: Iterable[str]) -> list[Link]:
    """The link targets of ``files`` in file and line order, each as written (the probe keeps the ``http(s)`` ones, after
    decoding their escapes and character references); a target written as ``http(s)://`` that the scan checked
    as a link into this repository (it has a ``link`` claim) or to any page of the repository named by
    ``source.url`` (an issue, a pull request, the wiki: a private one answers 404 to a request with no credentials)
    is left out. A target whose scheme is escaped (``https\\://x``) is no such link: the scan reads it as a path."""
    # mutation-ok[drop-filter]: a code span that holds a URL gives no claim, so no other kind has a target as its text
    own = {(c.file, c.line, c.claim) for c in scan.claims if c.kind == "link" and _HTTP_RE.match(c.claim)}
    slug, _ = own_repo.patterns(scan.repo_url)
    page = re.compile(rf"<?https?://(?:www\.)?github\.com/{re.escape(slug)}(?:[/?#>]|$)", re.IGNORECASE) if slug else None
    return [(f, n, target) for f in files for n, target, _ in split(scan.text(f)).links
            if (f, n, target) not in own and not (page and page.match(target))]
