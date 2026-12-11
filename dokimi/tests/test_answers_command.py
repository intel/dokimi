# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``answers generate``: the config, question and output-path helpers, and the command over them.

The documentation-source client and the model call are replaced with fakes, so the command runs
its whole body, through ``ArmRunner`` (#228 step 6), without a model or a network.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import dokimi.mcp.factory
import dokimi.questions.artifact
from dokimi.commands import answers
from dokimi.defaults import ANSWERING_METHOD_VERSION, DEFAULT_RETRIEVAL_TOP_K
# Imported before a test patches dokimi.mcp.factory: the command's import of it imports the pipeline, which binds
# the factory's functions by name, so a first import under a patch would keep the fakes for later tests.
from dokimi.orchestrator import arm_answering

_real_load_questions = dokimi.questions.artifact.load_questions


from tests.cli_refusal import refusal

def _args(**overrides) -> argparse.Namespace:
    base = dict(product="Lib", questions="q.json", top_k=None, model="gpt-x", provider="openai",
                rerank_threshold=0.5, debug_retrieval=False, max_tokens=100, concurrency=1,
                output=None, run_id=None, doc_source="context7", context7_id=None)
    base.update(overrides)
    return argparse.Namespace(**base)


def _point_config(monkeypatch, path: Path) -> None:
    monkeypatch.setattr("dokimi.config.runtime_config_path", lambda: path)


def test_missing_config_is_empty(tmp_path, monkeypatch):
    _point_config(monkeypatch, tmp_path / "absent.yaml")
    assert answers.load_runtime_config() == {}


def test_empty_config_file_is_empty(tmp_path, monkeypatch):
    path = tmp_path / "products.yaml"
    path.write_text("", encoding="utf-8")
    _point_config(monkeypatch, path)
    assert answers.load_runtime_config() == {}


def test_config_file_is_read(tmp_path, monkeypatch):
    path = tmp_path / "products.yaml"
    path.write_text("retrieval:\n  top_k: 7\n", encoding="utf-8")
    _point_config(monkeypatch, path)
    assert answers.load_runtime_config() == {"retrieval": {"top_k": 7}}


def test_invalid_yaml_config_exits(tmp_path, monkeypatch, capsys):
    path = tmp_path / "products.yaml"
    path.write_text("products: [unclosed\n", encoding="utf-8")
    _point_config(monkeypatch, path)
    with refusal() as exc:
        answers.load_runtime_config()
    assert exc.code == 2
    assert "invalid YAML" in exc.err


@pytest.mark.parametrize("text", ["products: 2026-99-99\n", "[" * 100000], ids=["bad-date", "deep"])
def test_answers_generate_exits_on_a_config_whose_yaml_does_not_load(tmp_path, monkeypatch, text):
    path = tmp_path / "products.yaml"
    path.write_text(text, encoding="utf-8")
    _point_config(monkeypatch, path)
    with refusal() as exc:
        answers.cmd_answers_generate(_args())
    assert exc.code == 2
    assert f"invalid YAML in {path}: " in exc.err


def test_non_utf8_config_exits_with_message(tmp_path, monkeypatch, capsys):
    path = tmp_path / "products.yaml"
    path.write_bytes(b"retrieval:\n  top_k: \xff\xfe\n")
    _point_config(monkeypatch, path)
    with refusal() as exc:
        answers.load_runtime_config()
    assert exc.code == 2
    assert f"cannot read {path}" in exc.err


def test_unreadable_config_exits_with_message(tmp_path, monkeypatch, capsys):
    path = tmp_path / "products.yaml"
    path.mkdir()  # a directory where the file should be: read_text raises OSError
    _point_config(monkeypatch, path)
    with refusal() as exc:
        answers.load_runtime_config()
    assert exc.code == 2
    assert f"cannot read {path}" in exc.err


def test_non_mapping_config_exits(tmp_path, monkeypatch, capsys):
    path = tmp_path / "products.yaml"
    path.write_text("- a\n- b\n", encoding="utf-8")
    _point_config(monkeypatch, path)
    with refusal() as exc:
        answers.load_runtime_config()
    assert exc.code == 2
    assert "expected a mapping" in exc.err


def test_non_utf8_config_exits(tmp_path, monkeypatch, capsys):
    path = tmp_path / "products.yaml"
    path.write_bytes(b"\xff\xfe\x00bad: [")
    _point_config(monkeypatch, path)
    with refusal() as exc:
        answers.load_runtime_config()
    assert exc.code == 2
    assert f"cannot read {path}" in exc.err


def test_unreadable_config_path_exits(tmp_path, monkeypatch, capsys):
    _point_config(monkeypatch, tmp_path)
    with refusal() as exc:
        answers.load_runtime_config()
    assert exc.code == 2
    assert f"cannot read {tmp_path}" in exc.err


@pytest.mark.parametrize(("text", "key"), [
    ("retrieval: 5", "retrieval"), ("products: [1]", "products"),
    ('retrieval: ""', "retrieval"), ("products: []", "products"),
])
def test_config_section_of_the_wrong_shape_exits(tmp_path, monkeypatch, capsys, text, key):
    path = tmp_path / "products.yaml"
    path.write_text(text, encoding="utf-8")
    _point_config(monkeypatch, path)
    with refusal() as exc:
        answers.load_runtime_config()
    assert exc.code == 2
    assert f"'{key}' in {path} must be a mapping" in exc.err


def test_questions_load_error_exits(monkeypatch, capsys):
    def fail(path):
        raise ValueError("record 3 has no question text")

    monkeypatch.setattr(dokimi.questions.artifact, "load_questions", fail)
    with refusal() as exc:
        answers._load_questions("q.json")
    assert exc.code == 2
    assert "record 3 has no question text" in exc.err


def test_output_path_precedence():
    assert answers._output_path(_args(output="x/out.json")) == Path("x/out.json")
    assert answers._output_path(_args(run_id="r1")) == Path("results/lib_r1/answers/Lib.json")
    assert answers._output_path(_args()) == Path("answers/Lib.json")


class _Docs:
    """A doc source with one chunk per query; keeps what each query asked for."""

    def __init__(self):
        self.asked = []

    def get_library_docs(self, library_id, query, max_results, max_tokens=None):
        self.asked.append({"library_id": library_id, "max_results": max_results, "max_tokens": max_tokens})
        return [{"content": f"{query} Use parallel_for over a blocked_range.", "source": "docs/loop.md"}]


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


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


@pytest.mark.parametrize("top_k, config_text, expected_top_k", [
    (5, "retrieval:\n  top_k: 7\n", 5),             # the flag wins over the config and the default
    (None, "retrieval:\n  top_k: 7\n", 7),          # else the config's retrieval.top_k
    (None, None, DEFAULT_RETRIEVAL_TOP_K),          # else the built-in default
    (None, "retrieval:\n", DEFAULT_RETRIEVAL_TOP_K),  # an empty section is the default
    (None, "products:\n", DEFAULT_RETRIEVAL_TOP_K),   # an empty products section does not matter
])
def test_generate_writes_answers_to_output_path(tmp_path, monkeypatch, capsys,
                                                top_k, config_text, expected_top_k):
    docs = _Docs()
    calls = _stub_generate(monkeypatch, tmp_path, docs)
    if config_text is not None:
        path = tmp_path / "products.yaml"
        path.write_text(config_text, encoding="utf-8")
        _point_config(monkeypatch, path)
    out = tmp_path / "out.json"

    answers.cmd_answers_generate(_args(output=str(out), top_k=top_k))

    # Each question asks the doc source once, for top_k docs within the retrieval budget, under the resolved id.
    assert docs.asked == [{"library_id": "/lib/id", "max_results": expected_top_k, "max_tokens": 100}] * 2
    assert len(calls) == 4  # a baseline and a docs answer per question
    saved = _read(out)
    assert [(r["question_id"], r["with_docs"]["doc_source"]) for r in saved["answers"]] == [
        ("q1", "docs/loop.md"), ("q2", "docs/loop.md")]
    assert saved["run_intent"] == "paired" and saved["method_version"] == ANSWERING_METHOD_VERSION
    stdout = capsys.readouterr().out
    assert "  Context arm:  2/2\n  Baseline:     2/2\n" in stdout and "Errors:" not in stdout
    assert f"Saved answers to {out}" in stdout
    assert not list(tmp_path.glob("*.partial.json"))  # the checkpoint is dropped once the file is saved


@pytest.mark.parametrize("debug", [True, False])
def test_debug_retrieval_writes_the_docs_arms_retrieval_counts(tmp_path, monkeypatch, debug):
    _stub_generate(monkeypatch, tmp_path)
    out = tmp_path / "out.json"

    answers.cmd_answers_generate(_args(output=str(out), debug_retrieval=debug, rerank_threshold=0.0))

    metas = [r["with_docs"].get("retrieval_metadata") for r in _read(out)["answers"]]
    if not debug:
        assert metas == [None, None]
        return
    # one doc came back per question and passed the rerank: no fallback
    assert [(m["raw_count"], m["after_rerank"], m["fallback_triggered"]) for m in metas] == [(1, 1, False)] * 2


def test_doc_source_none_asks_the_baseline_without_a_doc_client(tmp_path, monkeypatch, capsys):
    calls = _stub_generate(monkeypatch, tmp_path)

    def no_client(*args, **kwargs):
        raise AssertionError("--doc-source none must not build a documentation client")

    monkeypatch.setattr(dokimi.mcp.factory, "create_doc_source_client", no_client)
    monkeypatch.setattr(dokimi.mcp.factory, "resolve_library_id_for_product", no_client)
    out = tmp_path / "out.json"

    answers.cmd_answers_generate(_args(output=str(out), doc_source="none"))

    assert len(calls) == 2  # the baseline arm alone
    saved = _read(out)
    assert saved["run_intent"] == "knowledge"
    assert [r["with_docs"] for r in saved["answers"]] == [None, None]
    stdout = capsys.readouterr().out
    assert "Documentation source: none" in stdout
    assert "Context arm" not in stdout and "  Baseline:     2/2" in stdout


def test_generate_output_that_cannot_be_written_exits_2_naming_the_path(tmp_path, monkeypatch, capsys):
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")  # a regular file: nothing can be created below it
    target = blocker / "a.json"

    calls = _stub_generate(monkeypatch, tmp_path)
    with refusal() as exc:
        answers.cmd_answers_generate(_args(output=str(target)))
    assert exc.code == 2
    assert f"Error: cannot write {target}: " in exc.err
    assert calls == []  # refused before any answer is paid for


def test_generate_final_save_that_fails_exits_2_naming_the_path(tmp_path, monkeypatch, capsys):
    target = tmp_path / "a.json"
    real = arm_answering.save_artifact

    def save(kind, payload, path, *args, **kwargs):
        if kind == "answers":
            raise PermissionError(13, "Permission denied", f"{path}.123.0.tmp")
        return real(kind, payload, path, *args, **kwargs)

    _stub_generate(monkeypatch, tmp_path)
    monkeypatch.setattr(arm_answering, "save_artifact", save)
    with refusal() as exc:
        answers.cmd_answers_generate(_args(output=str(target)))
    assert exc.code == 2
    assert f"Error: cannot write {target}: Permission denied" in exc.err
    # The answers are paid for: the checkpoint keeps them, and the error says where.
    partial = tmp_path / "a.partial.json"
    assert f"(2 answered questions are kept in {partial})" in exc.err
    assert _read(partial)["partial"]["questions_recorded"] == 2


def test_a_checkpoint_that_cannot_be_saved_exits_2_naming_it_once(tmp_path, monkeypatch, capsys):
    import dokimi.artifacts

    real = dokimi.artifacts.save_artifact

    def save(kind, payload, path, *args, **kwargs):
        if kind == "arms":
            raise OSError(28, "No space left on device")
        return real(kind, payload, path, *args, **kwargs)

    calls = _stub_generate(monkeypatch, tmp_path)
    monkeypatch.setattr(dokimi.artifacts, "save_artifact", save)
    with refusal() as exc:
        answers.cmd_answers_generate(_args(output=str(tmp_path / "a.json")))
    assert exc.code == 2
    assert exc.err.startswith(f"Error: cannot write {tmp_path / 'a.partial.json'}: [Errno 28] No space left on device")
    assert len(calls) == 2  # the first question's; the run stops on the failed save
    assert not (tmp_path / "a.json").exists()


def test_generate_output_that_is_a_directory_exits_2_naming_the_path(tmp_path, monkeypatch, capsys):
    target = tmp_path / "outdir"
    target.mkdir()

    calls = _stub_generate(monkeypatch, tmp_path)
    with refusal() as exc:
        answers.cmd_answers_generate(_args(output=str(target)))
    assert exc.code == 2
    assert f"Error: cannot write {target}: " in exc.err
    assert calls == []  # refused before any answer is paid for


def test_a_checkpoint_that_cannot_be_named_is_refused_before_any_answer(tmp_path, monkeypatch, capsys):
    import dokimi.commands.arms

    def no_name(out):
        raise OSError(36, "File name too long")

    calls = _stub_generate(monkeypatch, tmp_path)
    monkeypatch.setattr(dokimi.commands.arms, "fresh_partial_destination", no_name)
    target = tmp_path / "a.json"
    with refusal() as exc:
        answers.cmd_answers_generate(_args(output=str(target)))
    assert exc.code == 2
    assert f"Error: cannot write {target}: [Errno 36] File name too long" in exc.err
    assert calls == []


@pytest.mark.parametrize("payload", ['{"questions": []}', "[]"])
def test_an_empty_question_set_is_refused_before_any_answer(tmp_path, monkeypatch, capsys, payload):
    calls = _stub_generate(monkeypatch, tmp_path)
    monkeypatch.setattr(dokimi.questions.artifact, "load_questions", _real_load_questions)  # the real loader
    path = tmp_path / "empty.json"
    path.write_text(payload, encoding="utf-8")
    out = tmp_path / "a.json"
    with refusal() as exc:
        answers.cmd_answers_generate(_args(questions=str(path), output=str(out)))
    assert exc.code == 2
    assert f"Error: No questions to answer: {path} has no questions" in exc.err
    assert calls == [] and not out.exists()


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="POSIX permission bits; root ignores them")
def test_an_answers_file_in_a_directory_that_takes_no_new_file_is_refused_before_any_answer(tmp_path, monkeypatch,
                                                                                             capsys):
    """The answers file takes a write in place, but its checkpoint cannot be created beside it."""
    locked = tmp_path / "locked"
    locked.mkdir()
    target = locked / "answers.json"
    target.write_text("{}", encoding="utf-8")
    calls = _stub_generate(monkeypatch, tmp_path)
    locked.chmod(0o555)
    try:
        with refusal() as exc:
            answers.cmd_answers_generate(_args(output=str(target)))
    finally:
        locked.chmod(0o755)
    assert exc.code == 2
    assert f"Error: cannot write {target}: {locked} takes no new file for the checkpoint" in exc.err
    assert calls == []
    assert target.read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize("kind", ["missing", "directory"])
def test_generate_unreadable_questions_exits_2_naming_the_path(tmp_path, monkeypatch, capsys, kind):
    _point_config(monkeypatch, tmp_path / "absent.yaml")
    path = tmp_path / "q.json"
    if kind == "directory":
        path.mkdir()
    with refusal() as exc:
        answers.cmd_answers_generate(_args(questions=str(path)))
    assert exc.code == 2
    assert f"Error: cannot read {path}" in exc.err


@pytest.mark.parametrize("value", ["0", "-1", '"3"', "true"])
def test_a_config_top_k_that_is_not_a_positive_int_exits_2(tmp_path, monkeypatch, capsys, value):
    # top_k reaches the doc source as max_results: 0 would make every answer a placeholder.
    path = tmp_path / "products.yaml"
    path.write_text(f"retrieval:\n  top_k: {value}\n", encoding="utf-8")
    _point_config(monkeypatch, path)
    monkeypatch.setattr(dokimi.questions.artifact, "load_questions",
                        lambda path: pytest.fail("questions loaded after a bad top_k"))
    with refusal() as exc:
        answers.cmd_answers_generate(_args())
    assert exc.code == 2
    assert "retrieval.top_k in the config must be a positive integer" in exc.err


@pytest.mark.parametrize("value", ["0", "-1"])
def test_top_k_flag_below_one_is_refused(capsys, value):
    from dokimi.cli import build_parser

    with refusal() as exc:
        build_parser().parse_args(["answers", "generate", "--product", "L",
                                   "--questions", "q.json", "--top-k", value])
    assert exc.code == 2
    assert "--top-k" in exc.err


def test_a_row_with_a_question_and_a_different_question_text_is_refused_before_any_answer(tmp_path, monkeypatch,
                                                                                           capsys):
    row = {"id": "q1", "question": "How do I split a loop revised?", "question_text": "How do I split a loop?"}
    calls = _stub_generate(monkeypatch, tmp_path, questions=[row])
    with refusal() as exc:
        answers.cmd_answers_generate(_args(output=str(tmp_path / "a.json")))
    assert exc.code == 2
    assert ("q.json: question 'q1' has a question 'How do I split a loop revised?' and a different "
            "question_text 'How do I split a loop?'") in exc.err
    assert calls == []


def test_a_row_with_the_same_text_in_question_and_question_text_is_answered(tmp_path, monkeypatch, capsys):
    row = {"id": "q1", "question": "How do I split a loop?", "question_text": "How do I split a loop? "}
    _stub_generate(monkeypatch, tmp_path, questions=[row])
    answers.cmd_answers_generate(_args(output=str(tmp_path / "a.json")))
    (record,) = json.loads((tmp_path / "a.json").read_text(encoding="utf-8"))["answers"]
    assert record["question_text"].strip() == "How do I split a loop?"
    assert record["with_docs"]["answer"]


def test_a_chunk_grounded_question_keeps_its_question_source_beside_its_chunk(tmp_path, monkeypatch, capsys):
    row = {"id": "q1", "question": "How do I split a loop?", "question_source": "chunk",
           "ground_truth_chunk": "parallel_for splits a range."}
    _stub_generate(monkeypatch, tmp_path, questions=[row])
    answers.cmd_answers_generate(_args(output=str(tmp_path / "a.json")))
    (record,) = json.loads((tmp_path / "a.json").read_text(encoding="utf-8"))["answers"]
    assert (record["ground_truth_chunk"], record["question_source"]) == ("parallel_for splits a range.", "chunk")
