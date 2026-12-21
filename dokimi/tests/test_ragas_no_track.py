# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2058: dokimi turns ragas's usage report off before the first import of ragas, on every path.

ragas 0.4.4 posts usage analytics unless ``RAGAS_DO_NOT_TRACK`` is set (read in its source, not
run). A fake ``ragas`` that records the variable when it is imported stands in for it, so the
test needs neither the extra nor a network.
"""

from __future__ import annotations

import importlib.abc
import importlib.util
import os
import sys
import types
from typing import Any

import pytest

from dokimi.eval.ragas_eval import RagasEvaluator, _import_ragas_runtime

VAR = "RAGAS_DO_NOT_TRACK"
PACKAGES = {"ragas", "langchain_core", "langchain_openai", "langchain_anthropic", "datasets"}
ATTRS: dict[str, dict[str, Any]] = {
    "datasets": {"Dataset": object},
    "ragas": {"evaluate": object},
    "ragas.llms": {"LangchainLLMWrapper": lambda llm: llm},
    "ragas.embeddings": {"LangchainEmbeddingsWrapper": lambda emb: emb},
    "ragas.metrics": {"Faithfulness": lambda **kw: kw},
    "langchain_openai": {"ChatOpenAI": lambda **kw: kw, "OpenAIEmbeddings": lambda **kw: kw},
    "langchain_anthropic": {"ChatAnthropic": lambda **kw: kw},
    "langchain_core": {},
    "langchain_core.language_models": {"BaseChatModel": object},
}


class _Recorder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Serves the fake modules and notes the variable as each one is executed."""

    def __init__(self) -> None:
        self.seen: dict[str, str | None] = {}

    def find_spec(self, name, path=None, target=None):
        if name not in ATTRS:
            return None
        return importlib.util.spec_from_loader(name, self, is_package=name in PACKAGES)

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        self.seen[module.__name__] = os.environ.get(VAR)
        for key, value in ATTRS[module.__name__].items():
            setattr(module, key, value)
        if module.__name__ in PACKAGES:
            module.__path__ = []


@pytest.fixture
def imports(monkeypatch):
    """The fake modules in place of the real ones, the variable unset, and the log of what each saw."""
    for name in ATTRS:
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
        monkeypatch.delitem(sys.modules, name)
    recorder = _Recorder()
    monkeypatch.setattr(sys, "meta_path", [recorder, *sys.meta_path])
    monkeypatch.setenv("OPENAI_API_KEY", "offline-dummy")
    monkeypatch.setenv(VAR, "placeholder")
    monkeypatch.delenv(VAR)
    return recorder


def _evaluator() -> RagasEvaluator:
    evaluator = object.__new__(RagasEvaluator)
    evaluator.llm_model, evaluator.provider, evaluator.api_key = "m", "openai", None
    evaluator._ragas_llm = None
    return evaluator


SITES = {
    "runtime": lambda: _import_ragas_runtime(),
    "llm": lambda: _evaluator()._build_ragas_llm(),
    "metric": lambda: _evaluator()._metric("faithfulness"),
    "embeddings": lambda: _evaluator()._build_ragas_embeddings(),
}


@pytest.mark.parametrize("site", SITES)
def test_every_import_of_ragas_finds_the_report_turned_off(imports, site):
    SITES[site]()
    ragas_seen = {k: v for k, v in imports.seen.items() if k.startswith("ragas")}
    assert ragas_seen
    assert set(ragas_seen.values()) == {"true"}
    assert os.environ[VAR] == "true"


@pytest.mark.parametrize("site", SITES)
@pytest.mark.parametrize("value", ["false", "", "0"])
def test_a_value_the_user_set_is_left_alone(imports, monkeypatch, site, value):
    monkeypatch.setenv(VAR, value)
    SITES[site]()
    ragas_seen = {k: v for k, v in imports.seen.items() if k.startswith("ragas")}
    assert ragas_seen
    assert set(ragas_seen.values()) == {value}
    assert os.environ[VAR] == value
