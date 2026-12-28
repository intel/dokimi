# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""What the ``--baseline`` report resolved or failed, for a span that is a claim only because it was one there (#2089).

A backticked name the tree declares nowhere is mostly prose (``git``, ``Run workflow``), so it is no claim. One that
resolved at the baseline still is: the check adds it as ``unresolved``, and :func:`.config._regress` makes it ``fail_regressed``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..static import status_class

if TYPE_CHECKING:
    from .core import Scan

KEY = "resolved_before"  # in the scan's cache: the keys of :func:`resolved_keys`, set by ``scan_repo``


def resolved_keys(baseline: tuple[dict[str, Any], str] | None) -> frozenset[tuple[str, str, str]]:
    """``(file, kind, claim)`` of each claim the baseline (its report and source) resolved, failed or ignored, so the next report keeps it."""
    claims = [] if baseline is None else baseline[0].get("claims") or []
    return frozenset((str(c.get("file")), str(c.get("kind")), str(c.get("claim"))) for c in claims
                     if status_class(str(c.get("status", ""))) in ("ok", "fail") or c.get("status") == "unresolved_ignored")


def was_resolved(scan: Scan, file: str, kind: str, claim: str) -> bool:
    """Whether :func:`resolved_keys` of the baseline holds ``claim`` of this kind in ``file``; ``False`` for a scan with no baseline."""
    return (file, kind, claim) in scan.cached(KEY, frozenset)
