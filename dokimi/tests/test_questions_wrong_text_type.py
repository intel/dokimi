# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval questions review|analyze|refine` exit 2 on a question whose text is not a string (#2038).

docs/quickstart.md ("Exit codes"): a malformed input file exits 2. The file parses and holds a value of the
wrong type inside; the refusal names the file, the record and the type, before any model call.
"""

from __future__ import annotations

import json

import pytest

from dokimi import cli
from dokimi.commands.questions import _panel_questions
from dokimi.files import InputError

RECORD = {"category": "installation", "difficulty": "easy", "expected_topics": ["install"], "id": "q1",
          "level": "triage", "text": "How do I install it?"}
WRONG = [(42, "a number"), (1.5, "a number"), (True, "a boolean"), (False, "a boolean"), ([], "an array"),
         (["a"], "an array"), ({}, "an object"), ({"a": 1}, "an object")]


def _file(tmp_path, record, name="questions.json"):
    path = tmp_path / name
    path.write_text(json.dumps({"library": "demo", "questions": [record], "schema_version": "questions.v1"}),
                    encoding="utf-8")
    return path


def _cli(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    try:
        cli.main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


@pytest.mark.parametrize("key", ["text", "question"])
@pytest.mark.parametrize(("value", "kind"), WRONG)
def test_panel_questions_refuses_a_text_of_another_type(key, value, kind):
    with pytest.raises(InputError) as exc:
        _panel_questions({"questions": [{"id": "q1", key: value}]}, "qs.json")

    assert str(exc.value) == f"--questions qs.json: question 0 (id 'q1'): `{key}` is {kind}, not a string"


def test_panel_questions_names_the_record_without_an_id_by_its_index():
    with pytest.raises(InputError, match=r"question 1: `text` is a number, not a string"):
        _panel_questions({"questions": [{"text": "ok"}, {"text": 7}]}, "qs.json")


@pytest.mark.parametrize("record", [{"id": "q1"}, {"id": "q1", "text": None}, {"id": "q1", "text": ""},
                                    {"id": "q1", "question": None, "text": None}])
def test_panel_questions_drops_an_absent_null_or_empty_text_as_before(record):
    questions, _recorded = _panel_questions({"questions": [record, {"text": " kept "}]}, "qs.json")

    assert questions == ["kept"]


def test_panel_questions_reads_a_string_text_and_a_question_that_wins():
    questions, _ = _panel_questions({"questions": [{"question": " a ", "text": "b"}, "plain", {"text": "c"}]},
                                    "qs.json")

    assert questions == ["a", "plain", "c"]


@pytest.mark.parametrize(("leaf", "value", "kind"), [
    *(("review", v, k) for v, k in WRONG), *(("analyze", v, k) for v, k in WRONG),
    *(("refine", v, k) for v, k in WRONG),  # refine upgrades the set, but names the key as written
])
def test_leaf_exits_2_before_any_model_call(leaf, value, kind, tmp_path, monkeypatch, capsys, fake_llm):
    path = _file(tmp_path, {**RECORD, "text": value})
    monkeypatch.chdir(tmp_path)

    code = _cli(monkeypatch, "eval", "questions", leaf, "--questions", str(path), "--product", "x")

    err = capsys.readouterr().err
    assert code == 2
    assert f"Error: --questions {path}: question 0 (id 'q1'): `text` is {kind}, not a string" in err
    assert "Traceback" not in err
    assert fake_llm.requests == []
    assert sorted(p.name for p in tmp_path.iterdir()) == ["questions.json"]  # no report, no .rejected payload


def test_refine_exits_2_on_a_falsy_text_beside_an_empty_question(tmp_path, monkeypatch, capsys, fake_llm):
    path = _file(tmp_path, {**RECORD, "question": "", "text": False})
    monkeypatch.chdir(tmp_path)

    code = _cli(monkeypatch, "eval", "questions", "refine", "--questions", str(path), "--product", "x")

    err = capsys.readouterr().err
    assert code == 2
    assert f"Error: --questions {path}: question 0 (id 'q1'): `text` is a boolean, not a string" in err
    assert fake_llm.requests == []


@pytest.mark.parametrize(("record", "key"), [
    ({"question": False, "text": "How do I install it?"}, "question"),
    ({"question": "How do I install it?", "text": False}, "text"),
    ({"question": 7, "text": "How do I install it?"}, "question"),
    ({"question": "How do I install it?", "text": ["a"]}, "text"),
])
def test_refine_exits_2_on_a_wrong_typed_alias_beside_a_nonempty_string(record, key, tmp_path, monkeypatch, capsys,
                                                                        fake_llm):
    path = _file(tmp_path, {**RECORD, **record})
    monkeypatch.chdir(tmp_path)

    code = _cli(monkeypatch, "eval", "questions", "refine", "--questions", str(path), "--product", "x",
                "--fill-gaps")

    err = capsys.readouterr().err
    assert code == 2
    assert f"Error: --questions {path}: question 0 (id 'q1'): `{key}` is " in err and ", not a string" in err
    assert fake_llm.requests == []
    assert sorted(p.name for p in tmp_path.iterdir()) == ["questions.json"]


def test_a_valid_question_beside_a_text_of_another_type_still_loads_for_the_other_readers(tmp_path):
    from dokimi.questions.artifact import load_questions

    path = _file(tmp_path, {"id": "a", "question": "What is x?", "text": 5})

    assert load_questions(path).questions[0]["question"] == "What is x?"


@pytest.mark.parametrize("leaf", ["analyze", "refine"])
@pytest.mark.parametrize(("extra", "kind"), [("plain string", "a string"), (7, "a number"), (None, "null"),
                                              (["a"], "an array"), (True, "a boolean")])
def test_leaf_exits_2_on_a_record_that_is_not_an_object_among_objects(leaf, extra, kind, tmp_path, monkeypatch,
                                                                       capsys, fake_llm):
    path = tmp_path / "questions.json"
    path.write_text(json.dumps({"questions": [RECORD, extra]}), encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    code = _cli(monkeypatch, "eval", "questions", leaf, "--questions", str(path), "--product", "x")

    err = capsys.readouterr().err
    assert code == 2
    assert f"Error: --questions {path}: question 1 is {kind}, not an object" in err
    assert "Traceback" not in err
    assert fake_llm.requests == []


def test_leaf_review_with_json_prints_the_input_document(tmp_path, monkeypatch, capsys, fake_llm):
    path = _file(tmp_path, {**RECORD, "text": 42})
    monkeypatch.chdir(tmp_path)

    code = _cli(monkeypatch, "eval", "questions", "review", "--questions", str(path), "--product", "x", "--json")

    assert code == 2
    assert json.loads(capsys.readouterr().out)["status"] == "failed"
    assert fake_llm.requests == []


def test_a_string_text_still_reaches_the_model(tmp_path, monkeypatch, capsys, fake_llm):
    fake_llm.respond = lambda _request: '{"difficulty": "beginner", "trivial": false, "reason": "r", "flags": []}'
    path = _file(tmp_path, RECORD)
    monkeypatch.chdir(tmp_path)

    code = _cli(monkeypatch, "eval", "questions", "analyze", "--questions", str(path), "--product", "x")

    capsys.readouterr()
    assert code == 0
    assert len(fake_llm.requests) == 1
