# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The claims a guidance file makes about CI configuration in prose: Python versions (:mod:`.versions`), jobs
(:mod:`.workflow_jobs`) and pre-commit hooks (:mod:`.precommit_hooks`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from . import precommit_hooks, versions, workflow_jobs
from .next_to import placed

if TYPE_CHECKING:  # mutation-ok[negate-condition]: annotations only, never evaluated, so these imports at run time change nothing
    from .core import Scan
    from .markdown import Pieces
    from .next_to import Placed


def check(scan: Scan, file: str, pieces: Pieces, spans: list[Placed] | None = None) -> None:
    """Add them for ``file``; ``spans`` is :func:`.next_to.placed` of ``pieces``, when the caller has it already."""
    versions.check(scan, file, pieces)
    spans = placed(pieces) if spans is None else spans  # mutation-ok[take-branch]: the caller's spans are placed(pieces) too; they only save reading the file twice
    workflow_jobs.check(scan, file, pieces, spans)
    precommit_hooks.check(scan, file, spans)
