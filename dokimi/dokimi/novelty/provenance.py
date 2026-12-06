# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Where a novelty number came from: the code, the artifact, the prompts and the models.

The ``provenance`` block lets a figure quoted from a novelty JSON be traced to the dokimi
build, the measured text and the prompt wording that produced it. The vendor fields extend
the same-model self-judge refusal to a warning for a judge of the answerer's vendor.
"""

from __future__ import annotations

import functools
import hashlib
from pathlib import Path

from dokimi import __version__
from dokimi.dokimi_commit import checkout_commit, source_root

# The vendor table lives in dokimi.model_names, where the eval judge warning reads it too.
from dokimi.model_names import UNKNOWN_VENDOR, vendor_of


def vendor_record(answerer_model: str, judge_model: str) -> dict:
    """``{answerer_vendor, judge_vendor, same_vendor}``; ``same_vendor`` is False when either is unknown."""
    answerer, judge = vendor_of(answerer_model), vendor_of(judge_model)
    return {
        "answerer_vendor": answerer,
        "judge_vendor": judge,
        "same_vendor": answerer == judge != UNKNOWN_VENDOR,
    }


def same_vendor_warning(record: dict) -> str | None:
    """The warning for a judge of the answerer's vendor, or ``None``."""
    if not record.get("same_vendor"):
        return None
    return (f"the judge and the answerer are both {record['judge_vendor']} models: a judge can "
            "favour answers of its own vendor; pass a --judge-model of another vendor")


def extractor_vendor_warning(extractor_model: str, answerer_model: str) -> str | None:
    """The warning for an answer key written by the answerer's vendor, or ``None``."""
    extractor_vendor = vendor_of(extractor_model)
    answerer_vendor = vendor_of(answerer_model)
    if extractor_vendor == UNKNOWN_VENDOR or extractor_vendor != answerer_vendor:
        return None
    return (f"the extractor ({extractor_model}) and the answerer ({answerer_model}) are both "
            f"{extractor_vendor} models: the answer key may favour answers from the same vendor."
            " Pass --extract-model with a model from another vendor.")


def prompts_sha256() -> str:
    """Digest of every novelty stage prompt, so a prompt edit is visible as a different measurement."""
    from . import atoms, classify, measure, needs, probes, retention

    mods = (atoms, classify, measure, needs, probes, retention)
    texts = sorted(f"{m.__name__}.{k}\0{v}" for m in mods for k, v in vars(m).items()
                   if k.endswith(("_PROMPT", "_SYSTEM")) and isinstance(v, str))
    return "sha256:" + hashlib.sha256("\0".join(texts).encode("utf-8", errors="surrogatepass")).hexdigest()


def _source_root() -> Path | None:
    """The directory holding dokimi's ``pyproject.toml`` (``name = "dokimi"``) this module loads from,
    or ``None`` for an installed wheel (its package sits in site-packages, with no project file)."""
    return source_root(__file__, 2)


@functools.lru_cache(maxsize=1)
def git_commit() -> str | None:
    """The HEAD of the git checkout this dokimi source runs from; ``None`` for an installed wheel
    or a source tree that is not a git checkout. A dokimi source tree vendored into another git
    repository records that repository's HEAD: the checkout is found from the source directory."""
    return checkout_commit(_source_root())


def provenance(*, artifact_digest: str | None, answerer_model: str, judge_model: str,
               context_framing: str) -> dict:
    """The ``provenance`` block of a novelty JSON output."""
    return {
        "dokimi_version": __version__,
        "git_commit": git_commit(),
        "artifact_digest": artifact_digest,
        "prompts_sha256": prompts_sha256(),
        "answerer_model": answerer_model,
        "judge_model": judge_model,
        "context_framing": context_framing,
        **vendor_record(answerer_model, judge_model),
    }
