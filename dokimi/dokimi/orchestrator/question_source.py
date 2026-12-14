# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Where the questions of a run with no `--questions-root` and no `--questions-from` come from."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from dokimi.orchestrator.question_sets import compute_question_set_hash

logger = logging.getLogger(__name__)

# Labels a run adds to the golden records it reads (EvaluationPipeline._load_custom_questions), so its cache has them.
_RUN_LABELS = ("source_type", "persona_id")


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


def _records_by_id(questions: List[Dict[str, Any]]) -> Dict[str, str]:
    """Each record without the run's labels, as canonical JSON, keyed by its id."""
    from dokimi.records import question_id

    return {repr(question_id(q)): json.dumps({k: v for k, v in q.items() if k not in _RUN_LABELS},
                                             sort_keys=True, default=str)
            for q in questions}


def cache_unlike_golden(cache: Path, cached: List[Dict[str, Any]], golden_path: Path,
                        golden: List[Dict[str, Any]]) -> Optional[str]:
    """Why the cached set cannot stand for the golden set that pins the run (#687), or None when it is that set.

    Every field of a record counts, not only the id and text of ``question_set_hash``: the judge reads
    ``ground_truth_chunk`` and ``expected_outcome`` from the records, so a golden set corrected since the cache
    was written makes the cache stale too.
    """
    cached_records, golden_records = _records_by_id(cached), _records_by_id(golden)
    if cached_records == golden_records:
        return None
    changed = sorted(k for k in cached_records.keys() & golden_records.keys() if cached_records[k] != golden_records[k])
    detail = f"; records that differ: {', '.join(changed)}" if changed else ""
    return (f"the cached question set {cache} (n={len(cached)}, hash={compute_question_set_hash(cached)}) differs "
            f"from the golden set {golden_path} (n={len(golden)}, hash={compute_question_set_hash(golden)}){detail}\n"
            "(benchmark run or batch: --force answers the golden set and replaces the cache; evaluate: use a fresh output "
            "directory)")
