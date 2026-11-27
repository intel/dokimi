# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run ``evaluate``'s answer and judge steps alone, on a doc source that finds nothing.

Since #228 step 4c the pipeline answers and judges through ``ArmRunner``: the judge step takes the
run the answer step made, not an answers list. :func:`answer_then_judge` replaces
``EvaluationPipeline.run`` with those two real steps on one question, so a test of a judge flag sees
the requests the command sends, answers included, and the eval file it writes.
"""

from __future__ import annotations

QUESTIONS = [{"id": "Q1", "question": "q"}]


class EmptyDocClient:
    """A doc source with no documents: every question is a retrieval miss."""

    def resolve_library_id(self, product: str) -> str:
        return "lib/id"

    def get_library_docs(self, library_id: str, query: str, **kwargs) -> list:
        return []


def answer_then_judge(monkeypatch) -> None:
    """``EvaluationPipeline.run`` answers :data:`QUESTIONS` and judges them, then fails the command."""
    from dokimi.orchestrator import EvaluationPipeline
    from dokimi.orchestrator import pipeline as pipeline_mod

    def run(self, **kw):
        arms = self._generate_answers(QUESTIONS, concurrency=1)
        self._evaluate_answers(arms, concurrency=1)
        raise RuntimeError("stop after the judge step")

    monkeypatch.setattr(pipeline_mod, "create_doc_source_client", lambda source: EmptyDocClient())
    monkeypatch.setattr(EvaluationPipeline, "run", run)
