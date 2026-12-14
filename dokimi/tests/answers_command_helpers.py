# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The inputs and fakes of the ``answers generate`` tests: the argparse namespace, a doc source, the questions file and
the stubbed command, shared by test_answers_command.py and the tests that run the same command."""

from __future__ import annotations

import argparse
from pathlib import Path
from types import SimpleNamespace

import dokimi.mcp.factory
import dokimi.questions.artifact  # noqa: F401 - the patch target is reached through the dokimi name

# Imported before a test patches dokimi.mcp.factory: the command's import of it imports the pipeline, which binds
# the factory's functions by name, so a first import under a patch would keep the fakes for later tests.
from dokimi.orchestrator import arm_answering  # noqa: F401 - the import is the point: it binds the pipeline first


def _args(**overrides) -> argparse.Namespace:
    base = dict(product="Lib", questions="q.json", top_k=None, model="gpt-x", provider="openai",
                rerank_threshold=0.5, debug_retrieval=False, max_tokens=100, concurrency=1,
                output=None, run_id=None, out_dir=None, doc_source="context7", context7_id=None)
    base.update(overrides)
    return argparse.Namespace(**base)


def _point_config(monkeypatch, path: Path) -> None:
    monkeypatch.setattr("dokimi.config.runtime_config_path", lambda: path)


class _Docs:
    """A doc source with one chunk per query; keeps what each query asked for."""

    def __init__(self):
        self.asked = []

    def get_library_docs(self, library_id, query, max_results, max_tokens=None):
        self.asked.append({"library_id": library_id, "max_results": max_results, "max_tokens": max_tokens})
        return [{"content": f"{query} Use parallel_for over a blocked_range.", "source": "docs/loop.md"}]


QUESTIONS = [{"id": "q1", "question": "How do I split a loop?"},
             {"id": "q2", "question": "How do I size a task arena?"}]


def _stub_generate(monkeypatch, tmp_path, docs=None, questions=QUESTIONS) -> list:
    """The command's inputs, its doc source and its model calls replaced; the answer calls it makes."""
    import dokimi.eval.arm_runner
    import dokimi.eval.reranker

    _point_config(monkeypatch, tmp_path / "absent.yaml")
    monkeypatch.setattr(dokimi.questions.artifact, "load_questions",
                        lambda path: SimpleNamespace(questions=questions))
    monkeypatch.setattr(dokimi.mcp.factory, "create_doc_source_client", lambda source: docs or _Docs())
    monkeypatch.setattr(dokimi.mcp.factory, "resolve_library_id_for_product",
                        lambda product, client, explicit_id=None: "/lib/id")
    monkeypatch.setattr(dokimi.eval.reranker, "SENTENCE_TRANSFORMERS_AVAILABLE", False)
    calls = []

    def call(**kwargs):
        calls.append(kwargs)
        return f"answer {len(calls)}", {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}

    monkeypatch.setattr(dokimi.eval.arm_runner, "llm_call_with_usage", call)
    return calls
