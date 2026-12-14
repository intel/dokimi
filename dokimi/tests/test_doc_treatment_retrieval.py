# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The docs arm's retrieval, the one path every answering command takes since #228 step 3.

For one config (top_k, retrieval budget, reranker) ``DocTreatment`` sends one
``get_library_docs`` request and keeps the best docs, also when the reranker
raises or drops every doc.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

from dokimi.eval.reranker import SimpleReranker
from dokimi.treatments.arms import DocTreatment

LIBRARY_ID = "uxlfoundation/oneTBB"
QUESTION = "How does parallel_for split a blocked_range into subranges?"


class RecordingClient:
    """A doc source that records the keywords of each request and returns fixed chunks."""

    def __init__(self, docs: Optional[List[Dict[str, Any]]] = None) -> None:
        self.calls: List[Dict[str, Any]] = []
        self.docs = DOCS if docs is None else docs

    def get_library_docs(self, **kwargs: Any) -> List[Dict[str, Any]]:
        self.calls.append(kwargs)
        return [dict(d) for d in self.docs]


DOCS = [
    {"source": "a.md", "content": "parallel_for splits a blocked_range into subranges recursively."},
    {"source": "b.md", "content": "The task_arena class limits concurrency."},
    {"source": "c.md", "content": "blocked_range subranges are split until the grain size; parallel_for runs each."},
    {"source": "d.md", "content": "How parallel_for splits a blocked_range into subranges: each subrange runs the body."},
    {"source": "e.md", "content": "Unrelated text about flow graphs."},
    {"source": "f.md", "content": "parallel_for splits blocked_range into subranges until grain size."},
]


class RaisingReranker:
    def rerank(self, question, docs):
        raise RuntimeError("reranker unavailable")


class DropAllReranker:
    def rerank(self, question, docs):
        return []


def _retrieve(top_k, retrieval_tokens, reranker=None, docs=None):
    client = RecordingClient(docs)
    arm = DocTreatment(client, name="docs", top_k=top_k, retrieval_tokens=retrieval_tokens,
                       reranker=reranker or SimpleReranker(threshold=0.3))
    cfg = arm.prepare(QUESTION, "oneTBB", library_id=LIBRARY_ID)
    return client.calls, [d["source"] for d in cfg.injected_context], cfg.metadata


@pytest.mark.parametrize("top_k,retrieval_tokens", [(3, 4000), (5, 1200)])
def test_doc_treatment_sends_one_request_and_keeps_the_best_docs(top_k, retrieval_tokens):
    calls, kept, meta = _retrieve(top_k, retrieval_tokens)

    assert calls == [
        {"library_id": LIBRARY_ID, "query": QUESTION, "max_results": top_k, "max_tokens": retrieval_tokens}
    ]
    # The lexical reranker keeps the four on-topic chunks of six; the arm answers from the best three.
    assert meta["after_rerank"] == 4
    assert len(kept) == 3 and kept[0] == "d.md"


def test_doc_treatment_without_a_budget_leaves_the_client_default():
    """The arms commands set no retrieval budget, so their request carries no max_tokens."""
    calls, _, _ = _retrieve(5, None)
    assert calls == [{"library_id": LIBRARY_ID, "query": QUESTION, "max_results": 5}]


def test_a_rerank_failure_keeps_the_raw_docs():
    """#228 D3: the shared path answers from the first raw docs, not with the no-docs placeholder."""
    _, kept, meta = _retrieve(5, 4000, reranker=RaisingReranker())

    assert kept == ["a.md", "b.md", "c.md"]
    assert meta["error"] == "rerank_failed"
    # Nothing was scored, so there is no top score (not 0), as before step 3 (PR #997 review).
    assert meta["top_score"] is None


def test_a_rerank_failure_reports_a_score_the_doc_source_gave():
    scored = [dict(d, relevance_score=0.5 - 0.1 * i) for i, d in enumerate(DOCS[:2])] + DOCS[2:3]
    _, _, meta = _retrieve(5, 4000, reranker=RaisingReranker(), docs=scored)

    assert meta["top_score"] == 0.5


@pytest.mark.parametrize("docs", [DOCS, DOCS[:1]], ids=["six", "one"])
def test_a_rerank_that_drops_every_doc_keeps_the_raw_count(docs):
    _, kept, meta = _retrieve(5, 4000, reranker=DropAllReranker(), docs=docs)

    assert kept == []
    assert {k: meta[k] for k in ("raw_count", "after_rerank", "top_score")} == {
        "raw_count": len(docs), "after_rerank": 0, "top_score": None,
    }


def test_a_doc_source_with_nothing_is_no_docs_and_no_error():
    _, kept, meta = _retrieve(5, 4000, docs=[])

    assert kept == []
    assert meta["raw_count"] == 0 and "error" not in meta
