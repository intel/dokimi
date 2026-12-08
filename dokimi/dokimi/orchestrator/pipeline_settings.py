# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Settings for one run of :class:`~dokimi.orchestrator.pipeline.EvaluationPipeline`."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from dokimi.defaults import (DEFAULT_ANSWER_MODEL, DEFAULT_ANSWER_PROVIDER, DEFAULT_JUDGE_MODEL, DEFAULT_JUDGE_PROVIDER,
                             DEFAULT_RETRIEVAL_TOP_K)
from dokimi.orchestrator.arm_answering import Checkpoint


@dataclass(frozen=True)
class EvaluationSettings:
    """
    The inputs of one pipeline run. ``EvaluationPipeline(settings=...)`` takes this
    object; ``EvaluationPipeline(**fields)`` builds it from the same fields.

    Fields:
        product: Product name (e.g., "oneDNN")
        output_dir: Base directory for outputs
        repo: GitHub repo (e.g., "oneapi-src/oneDNN").  Optional — when
            omitted, ``description`` must be provided so the LLM can
            generate personas without GitHub data.
        description: Plain-text description of the product.  Used as the
            sole signal for persona generation when ``repo`` is not given.
            Also useful to supplement GitHub data.
        custom_questions_path: Optional path to manual questions JSON
        model: LLM model for generation/answering
        provider: Provider for generation/answering
        judge_model: LLM model for evaluation
        judge_provider: Provider for evaluation
        judge_temperature: Optional judge sampling temperature; unset leaves
            the provider default
        personas_count: Target number of personas
        questions_per_topic: Questions per topic per persona
        top_k: Docs to retrieve before reranking
        rerank_threshold: Min relevance score
        debug_retrieval: Include retrieval metadata
        doc_source: Documentation source descriptor — 'context7' (default),
            'local:<path>', or 'url:<url>'
        context7_id: Explicit Context7 library ID (e.g., 'intel/mkl-dnn').
            Overrides the auto-resolved ID when doc_source is 'context7'.
        max_tokens_per_question: Token budget for documentation retrieved per question
        force_regen: Regenerate the question set even when a cached one exists
        questions_from: Reuse an existing question set (file, or a run
            directory holding questions/<product_key>.json).
        product_key: Registry key used for output file names and golden
            question-set lookup (defaults to ``product``).
        questions_root: Directory holding golden question sets named
            ``<product_key>_golden.json``, for example a checkout of the
            evaluation-content repository. When given and the file is
            present it is the run's whole question set and generation is
            skipped; when it is absent a warning is logged and questions are
            generated. Without this argument (and without
            ``custom_questions_path``) the run has no golden set.
        registry: ProductRegistry used to find the declared context7_id
            (default: the bundled products.yaml)
        judge_placeholder: No effect, warned: since method version 4 the
            context arm answers a question with no document found with the
            plain prompt, and that answer is judged (#228 step 4c)
        checkpoint: Makes the file the answered questions are kept in until
            the answers file is saved, from the answers path
            (``commands.arms.pipeline_checkpoint``); none by default
    """

    product: str
    output_dir: Path
    repo: Optional[str] = None
    description: Optional[str] = None
    custom_questions_path: Optional[Path] = None
    model: str = DEFAULT_ANSWER_MODEL
    provider: str = DEFAULT_ANSWER_PROVIDER
    judge_model: str = DEFAULT_JUDGE_MODEL
    judge_provider: str = DEFAULT_JUDGE_PROVIDER
    judge_temperature: Optional[float] = None
    personas_count: int = 5
    questions_per_topic: int = 2
    top_k: int = DEFAULT_RETRIEVAL_TOP_K
    rerank_threshold: float = 0.3
    debug_retrieval: bool = False
    doc_source: str = "context7"
    context7_id: Optional[str] = None
    max_tokens_per_question: int = 4000
    force_regen: bool = False
    questions_from: Optional[Path] = None
    product_key: Optional[str] = None
    questions_root: Optional[Path] = None
    registry: Optional[Any] = None
    judge_placeholder: bool = False
    checkpoint: Optional[Callable[[Path], Checkpoint]] = None
