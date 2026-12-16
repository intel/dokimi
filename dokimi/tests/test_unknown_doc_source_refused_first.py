# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1988: `evaluate` with a `--doc-source` of no known format exits 2 before the persona step makes a model call."""

from __future__ import annotations

import pytest

from dokimi import cli
from dokimi.files import InputError
from dokimi.mcp.factory import require_known_doc_source_format
from dokimi.orchestrator import pipeline as pipeline_mod
from dokimi.orchestrator.pipeline_settings import EvaluationSettings
from dokimi.personas import PersonaGenerator


def _count_model_calls(monkeypatch) -> list[str]:
    calls: list[str] = []

    def generate(self, **kwargs):
        calls.append("personas")
        raise AssertionError("the persona model was called for an unknown doc source")

    monkeypatch.setattr(PersonaGenerator, "generate_personas", generate)
    return calls


@pytest.mark.parametrize("value", ["/srv/nowhere", "nowhere/docs", "", "Local:/x", "none", "context7 "])
def test_evaluate_exits_2_on_an_unknown_doc_source_with_no_model_call(tmp_path, monkeypatch, capsys, value):
    calls = _count_model_calls(monkeypatch)
    monkeypatch.setattr("sys.argv", ["dokimi", "evaluate", "--product", "Lib", "--description", "d",
                                     "--out-dir", str(tmp_path / "run"), "--doc-source", value])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    err = capsys.readouterr().err
    assert exc.value.code == 2
    assert f"Error: Unknown --doc-source format: '{value}'. Valid formats: 'context7', 'local:<path>'" in err
    assert "Traceback" not in err and "Pipeline failed" not in err
    assert calls == []


def test_pipeline_run_refuses_an_unknown_doc_source_before_any_step(tmp_path, monkeypatch):
    calls = _count_model_calls(monkeypatch)
    pipeline = pipeline_mod.EvaluationPipeline(settings=EvaluationSettings(
        product="Lib", description="d", output_dir=tmp_path / "run", doc_source="/srv/nowhere"))
    with pytest.raises(InputError, match="Unknown --doc-source format: '/srv/nowhere'"):
        pipeline.run(concurrency=1)
    assert calls == []


@pytest.mark.parametrize("value", ["context7", "local:docs", "url:https://x.example", "okf:b", "mcp:cmd=x", "local:"])
def test_a_known_format_passes_the_format_check_and_builds_no_client(monkeypatch, value):
    def built(*args, **kwargs):
        raise AssertionError("a client was built")

    monkeypatch.setattr("dokimi.mcp.factory.create_doc_source_client", built)
    assert require_known_doc_source_format(value) is None


def test_pipeline_run_on_a_known_format_reaches_its_first_step(tmp_path, monkeypatch):
    class Reached(Exception):
        pass

    def first_step(self):
        raise Reached

    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "_read_question_inputs", first_step)
    pipeline = pipeline_mod.EvaluationPipeline(settings=EvaluationSettings(
        product="Lib", description="d", output_dir=tmp_path / "run", doc_source="url:https://x.example"))
    with pytest.raises(Reached):
        pipeline.run(concurrency=1)
