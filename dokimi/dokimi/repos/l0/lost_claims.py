# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The baseline's claims the head report no longer has: those of a guidance file the head does not scan (#2224).
It imports nothing of :mod:`.config`, which passes in what it needs, so the two form no cycle."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import Any

Key = tuple[str, str, str]


def scanned_less(payload: dict[str, Any], baseline: dict[str, Any], left: Counter, key: Callable[[dict[str, Any]], Key],
                 files: set[str] | None) -> dict[str, int]:
    """``no_longer_scanned`` of the ``baseline`` block: the baseline's failures not failed now (``left``) in a file its
    ``files`` list, the head's do not, and the head's tree (``files``) still holds.

    One warning names each such file, with or without a failure. Nothing is compared, and no key added, without the tree
    or when a report has no list of files. A key the head still claims (by a repository's ``--static`` output) is not counted here."""
    was, now = _paths(baseline.get("files")), _paths(payload.get("files"))
    if files is None or was is None or now is None:
        return {}
    lost = files.intersection(was).difference(now)
    if lost:
        payload.setdefault("warnings", []).append(
            f"the scan covers less than at the baseline: {', '.join(f for f in was if f in lost)}; a baseline failure there counts as no longer scanned, not fixed")
    claimed = {key(c) for c in payload["claims"]}
    return {"no_longer_scanned": sum(n for k, n in left.items() if k[0] in lost and k not in claimed)}


def _paths(files: Any) -> list[str] | None:
    """The paths of a report's ``files``, each a string or, in a repository's own or an older report, an object with ``path``; ``None`` when it is no list."""
    if not isinstance(files, list):
        return None
    paths = [f.get("path") if isinstance(f, dict) else f for f in files]
    return list(dict.fromkeys(p for p in paths if isinstance(p, str)))
