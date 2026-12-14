# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1368: `answers generate`, `evaluate` and a `local:`/`okf:` treatment arm refuse a missing doc-source path.

Each is refused as `eval questions generate` refuses it (`require_local_doc_source`, #1086): an `InputError`,
exit 2 through `cli.main`, before a client, the answering arms or a pipeline step is reached.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

import dokimi.mcp.factory
import dokimi.questions.artifact
from dokimi import cli
from dokimi.commands import answers
from dokimi.orchestrator import arm_answering
from dokimi.orchestrator import pipeline as pipeline_mod
from dokimi.treatments import create_treatment
from dokimi.treatments.arms import DocTreatment, MCPAgentTreatment
from dokimi.files import InputError
from dokimi.orchestrator.pipeline_settings import EvaluationSettings

PREFIXES = ["local", "okf"]


def _main(monkeypatch, *argv: str) -> int:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    return exc.value.code


def _unreached(what: str):
    def fail(*args, **kwargs):
        raise AssertionError(f"{what} was reached for a missing doc source")

    return fail


def _stub_answers(monkeypatch, tmp_path, answering):
    monkeypatch.setattr("dokimi.config.runtime_config_path", lambda: tmp_path / "absent.yaml")
    monkeypatch.setattr(dokimi.questions.artifact, "load_questions",
                        lambda path: SimpleNamespace(questions=[{"id": "q1", "question": "Q?"}]))
    monkeypatch.setattr(arm_answering, "PipelineArms", answering)


@pytest.mark.parametrize("prefix", PREFIXES)
def test_answers_generate_exits_2_on_a_missing_doc_source_before_the_answerer(tmp_path, monkeypatch, capsys, prefix):
    _stub_answers(monkeypatch, tmp_path, _unreached("the answering arms"))
    monkeypatch.setattr(dokimi.mcp.factory, "create_doc_source_client", _unreached("a doc-source client"))
    out = tmp_path / "answers.json"
    missing = tmp_path / "nope"

    code = _main(monkeypatch, "answers", "generate", "--product", "Lib", "--questions", "q.json",
                 "--doc-source", f"{prefix}:{missing}", "--out", str(out))

    assert code == 2
    assert f"Error: doc source path does not exist: {prefix}:{missing}" in capsys.readouterr().err


@pytest.mark.parametrize("out", ["newdir/sub/a.json", None])
def test_answers_generate_refused_on_a_missing_doc_source_makes_no_out_directory(tmp_path, monkeypatch, capsys, out):
    """The refusal leaves the working directory as it was: no --out parents, no default answers/."""
    _stub_answers(monkeypatch, tmp_path, _unreached("the answering arms"))
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    missing = tmp_path / "nope"

    code = _main(monkeypatch, "answers", "generate", "--product", "Lib", "--questions", "q.json",
                 "--doc-source", f"local:{missing}", *(["--out", out] if out else []))

    assert code == 2
    assert f"Error: doc source path does not exist: local:{missing}" in capsys.readouterr().err
    assert list(work.iterdir()) == []


@pytest.mark.parametrize("prefix", PREFIXES)
def test_answers_generate_runs_on_an_existing_doc_source(tmp_path, monkeypatch, prefix):
    from tests.answers_command_helpers import _Docs, _args, _stub_generate

    _stub_generate(monkeypatch, tmp_path)
    clients = {}

    def client(source):
        clients[source] = _Docs()
        return clients[source]

    monkeypatch.setattr(dokimi.mcp.factory, "create_doc_source_client", client)
    docs = tmp_path / "docs"
    docs.mkdir()  # a directory with no doc files is not refused

    answers.cmd_answers_generate(_args(output=str(tmp_path / "out.json"), doc_source=f"{prefix}:{docs}"))

    assert list(clients) == [f"{prefix}:{docs}"]
    assert len(clients[f"{prefix}:{docs}"].asked) == 2  # the docs arm retrieved from it for both questions
    assert (tmp_path / "out.json").is_file()


def test_evaluate_exits_2_on_a_missing_doc_source_before_any_step(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(pipeline_mod, "create_doc_source_client", _unreached("a doc-source client"))
    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "_read_question_inputs", _unreached("the first step"))
    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "_discover_personas", _unreached("persona discovery"))
    missing = tmp_path / "nope"

    code = _main(monkeypatch, "evaluate", "--product", "Lib", "--description", "d",
                 "--out-dir", str(tmp_path / "run"), "--doc-source", f"local:{missing}")

    assert code == 2
    assert f"Error: doc source path does not exist: local:{missing}" in capsys.readouterr().err


@pytest.mark.parametrize(("prefix", "sub"), [("local", ""), ("okf", ""), ("local", "/questions"), ("okf", "/reports")])
def test_evaluate_refuses_a_missing_doc_source_that_the_output_directory_would_create(tmp_path, monkeypatch, capsys,
                                                                                      prefix, sub):
    monkeypatch.setattr(pipeline_mod, "create_doc_source_client", _unreached("a doc-source client"))
    out_dir = tmp_path / "run"

    code = _main(monkeypatch, "evaluate", "--product", "Lib", "--description", "d",
                 "--out-dir", str(out_dir), "--doc-source", f"{prefix}:{out_dir}{sub}")

    assert code == 2
    assert "doc source path does not exist" in capsys.readouterr().err
    assert not out_dir.exists()


def test_pipeline_run_refuses_a_missing_doc_source_before_any_step(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "_read_question_inputs", _unreached("the first step"))
    missing = tmp_path / "nope"
    pipeline = pipeline_mod.EvaluationPipeline(settings=EvaluationSettings(product="Lib", description="d", output_dir=tmp_path / "run",
                                               doc_source=f"local:{missing}"))

    with pytest.raises(InputError, match=re.escape(f"doc source path does not exist: local:{missing}")):
        pipeline.run(concurrency=1)


def test_evaluate_exits_2_on_an_input_error_from_the_pipeline(tmp_path, monkeypatch, capsys):
    docs = tmp_path / "docs"
    docs.mkdir()

    def run(self, **kwargs):
        raise InputError("No questions to answer")

    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "run", run)

    code = _main(monkeypatch, "evaluate", "--product", "Lib", "--description", "d",
                 "--out-dir", str(tmp_path / "run"), "--doc-source", f"local:{docs}")

    assert code == 2
    assert "Error: No questions to answer" in capsys.readouterr().err


def test_evaluate_exits_1_on_a_plain_value_error_from_the_pipeline(tmp_path, monkeypatch, capsys):
    docs = tmp_path / "docs"
    docs.mkdir()

    def run(self, **kwargs):
        raise ValueError("bad artifact")

    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "run", run)

    code = _main(monkeypatch, "evaluate", "--product", "Lib", "--description", "d",
                 "--out-dir", str(tmp_path / "run"), "--doc-source", f"local:{docs}")

    assert code == 1
    assert "Pipeline failed: bad artifact" in capsys.readouterr().err


def test_evaluate_runs_its_first_step_on_an_existing_doc_source(tmp_path, monkeypatch):
    class Reached(Exception):
        pass

    def first_step(self):
        raise Reached

    monkeypatch.setattr(pipeline_mod.EvaluationPipeline, "_read_question_inputs", first_step)
    docs = tmp_path / "docs"
    docs.mkdir()
    pipeline = pipeline_mod.EvaluationPipeline(settings=EvaluationSettings(product="Lib", description="d", output_dir=tmp_path / "run",
                                               doc_source=f"local:{docs}"))

    with pytest.raises(Reached):
        pipeline.run(concurrency=1)


@pytest.mark.parametrize("spec", ["docs:local:", "docs:okf:", "agent:local:", "agent:okf:"])
def test_a_local_arm_with_a_missing_path_is_refused_when_built(tmp_path, monkeypatch, spec):
    monkeypatch.setattr(dokimi.mcp.factory, "create_doc_source_client", _unreached("a doc-source client"))
    missing = tmp_path / "nope"
    source = spec.split(":", 1)[1] + str(missing)

    with pytest.raises(InputError, match=re.escape(f"doc source path does not exist: {source}")):
        create_treatment(spec + str(missing))


def test_subjects_run_exits_2_on_a_doc_source_subject_whose_path_is_missing(tmp_path, monkeypatch, capsys):
    descriptor = tmp_path / "subject.toml"
    descriptor.write_text('[subject]\nid = "s"\nkind = "doc-source"\nref = "local:docs"\n'
                          '[suite]\nproducts = ["a"]\nquestions = ["q.json"]\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    code = _main(monkeypatch, "subjects", "run", str(descriptor))

    assert code == 2
    assert "Error: doc source path does not exist: local:docs" in capsys.readouterr().err
    assert not (tmp_path / "results").exists()


@pytest.mark.parametrize(("spec", "built"), [("docs:local:", DocTreatment), ("docs:okf:", DocTreatment),
                                             ("agent:local:", MCPAgentTreatment), ("agent:okf:", MCPAgentTreatment)])
def test_a_local_arm_with_an_existing_path_is_built(tmp_path, spec, built):
    assert type(create_treatment(spec + str(tmp_path))) is built
