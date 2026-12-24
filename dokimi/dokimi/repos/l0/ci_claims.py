# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The claims a guidance file makes about CI configuration in prose: Python versions (:mod:`.versions`) and jobs (:mod:`.workflow_jobs`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from . import versions, workflow_jobs
from .next_to import placed

if TYPE_CHECKING:
    from .core import Scan
    from .markdown import Pieces


def check(scan: Scan, file: str, pieces: Pieces) -> None:
    versions.check(scan, file, pieces)
    workflow_jobs.check(scan, file, pieces, placed(pieces))
