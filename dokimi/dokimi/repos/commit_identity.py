# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The identity and date of the commits workspace preparation makes (contract §3), and git's environment for them."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta

from .source import isolated_git_env

SNAPSHOT_AUTHOR = ("dokimi", "dokimi@example.invalid")
REVIEW_AUTHOR = ("Contributor", "contributor@example.invalid")
FIXED_DATE = "2000-01-01T00:00:00+00:00"
_DATE_SPAN_S = 365 * 24 * 3600


def cell_date(cell: str) -> str:
    """The commit date of a ``repo run --commit-per-cell`` cell: ``FIXED_DATE`` plus under 365 days, taken from
    a SHA-256 of the cell's name (contract §3)."""
    digest = hashlib.sha256(cell.encode("utf-8", errors="surrogatepass")).digest()
    offset = timedelta(seconds=int.from_bytes(digest, "big") % _DATE_SPAN_S)
    return (datetime.fromisoformat(FIXED_DATE) + offset).isoformat()


def _git_env(author: tuple[str, str], date: str = FIXED_DATE) -> dict[str, str]:
    """git with no user or system configuration (:func:`~.source.isolated_git_env`) and a fixed identity and date."""
    name, email = author
    return {**isolated_git_env(), "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_NAME": name,
            "GIT_COMMITTER_EMAIL": email, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
