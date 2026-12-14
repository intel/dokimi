# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1477: `benchmark run|batch` refuse a missing `local:`/`okf:` doc source that the output directory would create.

Same promise as `evaluate` (tests/test_missing_doc_source_refused.py, "an `InputError`, exit 2 ... before a client, the
answering arms or a pipeline step is reached"): the check runs before `EvaluationPipeline(...)` makes `personas/`,
`questions/`, `answers/`, `eval/` and `reports/` under the output directory.
"""

from __future__ import annotations

import re

import pytest

from dokimi.cli import build_parser
from dokimi.commands import benchmark
from dokimi.defaults import DEFAULT_RESULTS_SUFFIX
from dokimi.files import InputError
from dokimi.orchestrator import pipeline as pipeline_mod
from dokimi.registry import ProductEntry


@pytest.fixture(autouse=True)
def _provider_keys(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")


@pytest.fixture(autouse=True)
def _pipeline_calls(monkeypatch) -> list[str]:
    """No step runs, so no model is called: `run` only records the doc source it was built with."""
    seen: list[str] = []
    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "run",
                        lambda self, **kwargs: seen.append(self.doc_source) or {})
    return seen


def _entry(doc_sources=("context7",)) -> ProductEntry:
    return ProductEntry(key="lib", name="Lib", description="d", doc_sources=list(doc_sources))


class _Registry:
    def __init__(self, entry: ProductEntry):
        self.entry = entry

    def get(self, key: str) -> ProductEntry:
        return self.entry

    def list(self) -> list[ProductEntry]:
        return [self.entry]


def _run(entry: ProductEntry, out, doc_source):
    return benchmark._run_single_library(entry, output_dir=str(out), model="m", provider="openai",
                                         judge_model="j", doc_source_override=doc_source)


@pytest.mark.parametrize(("prefix", "sub"), [("local", ""), ("okf", ""), ("local", "/questions"), ("okf", "/reports")])
def test_run_refuses_a_missing_doc_source_that_the_output_directory_would_create(tmp_path, prefix, sub):
    out = tmp_path / "run"

    with pytest.raises(InputError, match=re.escape(f"doc source path does not exist: {prefix}:{out}{sub}")):
        _run(_entry(), out, f"{prefix}:{out}{sub}")

    assert not out.exists()


def test_run_refuses_a_missing_doc_source_through_the_command(tmp_path, monkeypatch):
    out = tmp_path / "run"
    monkeypatch.setattr(benchmark, "load_registry", lambda args: _Registry(_entry()))
    args = build_parser().parse_args(["benchmark", "run", "--library", "lib", "--out-dir", str(out),
                                      "--doc-source", f"local:{out}"])

    with pytest.raises(InputError, match="doc source path does not exist"):
        benchmark.cmd_benchmark_run(args)

    assert not out.exists()


def test_run_refuses_a_missing_doc_source_outside_the_output_directory(tmp_path):
    out = tmp_path / "run"

    with pytest.raises(InputError, match="doc source path does not exist"):
        _run(_entry(), out, f"local:{tmp_path / 'nope'}")

    assert not out.exists()


@pytest.mark.parametrize("source", ["local:{docs}", "okf:{docs}", "context7", "none"])
def test_run_builds_the_pipeline_for_a_source_that_exists_or_is_not_local(tmp_path, _pipeline_calls, source):
    docs = tmp_path / "docs"
    docs.mkdir()
    seen = _pipeline_calls
    out = tmp_path / "run"

    result = _run(_entry(), out, source.format(docs=docs))

    assert result["status"] == "ok"
    assert seen == [source.format(docs=docs)]
    assert (out / "questions").is_dir()


def test_batch_refuses_a_registry_doc_source_under_its_own_output_directory(tmp_path, monkeypatch, capsys):
    batch_out = tmp_path / "results"
    entry = _entry([f"local:{batch_out}/lib{DEFAULT_RESULTS_SUFFIX}"])
    monkeypatch.setattr(benchmark, "load_registry", lambda args: _Registry(entry))
    args = build_parser().parse_args(["benchmark", "batch", "--libraries", "lib", "--out-dir", str(batch_out)])

    with pytest.raises(SystemExit) as exc:
        benchmark.cmd_benchmark_batch(args)

    assert exc.value.code == 1
    assert "doc source path does not exist" in capsys.readouterr().err
    assert not batch_out.exists()
