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


def check(scan: Scan, file: str, pieces: Pieces) -> None:
    versions.check(scan, file, pieces)
    spans = placed(pieces)
    workflow_jobs.check(scan, file, pieces, spans)
    precommit_hooks.check(scan, file, spans)
