# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Claims of the reference links of a guidance file: ``[text][label]`` and ``[label][]`` against the labels the file defines."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .markdown import normalize_label

if TYPE_CHECKING:
    from .core import Scan
    from .markdown import Pieces


def check_references(scan: Scan, file: str, pieces: Pieces) -> None:
    """One ``link`` claim per full or collapsed reference: ``ok`` when the file defines its label, else ``fail``."""
    for n, label, written, ctx in pieces.refs:
        if normalize_label(label) in pieces.labels:
            scan.add(file, n, "link", written, "ok", f"[{label}] is defined in {file}", ctx)
        else:
            scan.add(file, n, "link", written, "fail", f"no reference definition [{label}] in {file}", ctx)


def reference_hint(labels: dict[str, str], target: str) -> str:
    """The end of the reason of an inline link whose target is a label the file defines: it was likely a reference."""
    spelled = labels.get(normalize_label(target))
    if spelled is None:
        return ""
    return f"; [{spelled}] is a reference definition of this file: [{spelled}][{spelled}]?"
