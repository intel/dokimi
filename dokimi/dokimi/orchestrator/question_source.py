# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Where the questions of a run with no `--questions-root` and no `--questions-from` come from."""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def warn_unpinned_questions(cache: Path, force_regen: bool, product_key: str) -> None:
    """Say whether such a run reuses the output directory's cached questions or generates new ones (#1309)."""
    if cache.exists() and not force_regen:
        logger.info(
            f"no questions root given; reusing the questions cached in {cache}. "
            "Use a fresh --out-dir or --force to generate new ones"
        )
    else:
        logger.warning(
            f"no questions root given; questions will be generated for {product_key.lower()} "
            "instead of read from a curated golden set. Pass --questions-root <checkout>/questions, "
            "or reuse an earlier run's set, to measure against a fixed set"
        )
