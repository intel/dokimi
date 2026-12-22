# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A questions file nested too deep to parse is refused with exit 2 and its name, not a RecursionError (#2038).

`load_questions` read a file given without `flag` with a bare `json.loads`. docs/quickstart.md ("Exit codes"): a
malformed input file exits 2. Each command that reads a questions file without a flag is run over a file whose
`expected_topics` is 100,000 nested arrays, parsed on a 256 KiB stack on Python 3.14+: there a larger stack parses it
(tests/small_stack.py).
"""

from __future__ import annotations

import json

import pytest

from dokimi.artifacts import ArtifactValidationError
from dokimi.files import InputError
from dokimi.questions.artifact import load_questions
from tests import cli_faults as faults
from tests.small_stack import on_a_small_stack

DEEP = "[" * 100000 + "]" * 100000
# what the interpreter says of a parse that went too deep: Python 3.14's json reports a stack overflow instead
DEPTH_REASONS = ("maximum recursion depth exceeded", "Stack overflow")
RECORD = '{"id": "q1", "question": "How do I install it?", "expected_topics": %s}'


def _deep_file(tmp_path, where="inside"):
    path = tmp_path / "questions.json"
    path.write_text(DEEP if where == "top" else '{"questions": [%s]}' % (RECORD % DEEP), encoding="utf-8")
    return path


@pytest.mark.parametrize("where", ["inside", "top"])
def test_load_questions_without_a_flag_refuses_a_file_nested_too_deep(where, tmp_path):
    path = _deep_file(tmp_path, where)

    with pytest.raises(InputError) as exc:
        on_a_small_stack(lambda: load_questions(path))

    assert str(exc.value).startswith(tuple(f"{path} is not valid JSON: {reason}" for reason in DEPTH_REASONS))


@pytest.mark.parametrize("where", ["inside", "top"])
def test_load_questions_with_a_flag_still_names_the_option(where, tmp_path):
    path = _deep_file(tmp_path, where)

    with pytest.raises(InputError) as exc:
        on_a_small_stack(lambda: load_questions(path, flag="--questions"))

    assert str(exc.value).startswith(tuple(f"--questions {path}: {reason}" for reason in DEPTH_REASONS))


@pytest.mark.parametrize(("text", "exception"), [
    ("{not json", json.JSONDecodeError),  # a syntax error is the caller's to name, as before
    ("{}", ArtifactValidationError), ('{"questions": null}', ArtifactValidationError),
    ('{"questions": {"q": 1}}', ArtifactValidationError), ('"x"', ArtifactValidationError),
])
def test_load_questions_without_a_flag_still_raises_what_it_raised_for_other_faults(text, exception, tmp_path):
    path = tmp_path / "questions.json"
    path.write_text(text, encoding="utf-8")

    with pytest.raises(exception):
        load_questions(path)


def test_load_questions_without_a_flag_still_reads_a_good_file(tmp_path):
    path = tmp_path / "questions.json"
    path.write_text('{"questions": [%s]}' % (RECORD % '["install"]'), encoding="utf-8")

    assert [q["question"] for q in load_questions(path).questions] == ["How do I install it?"]


# The callers of load_questions that give it no flag, as the bad-path contract names them.
CALLERS = [
    ("answers generate", "--questions"),
    ("report generate", "--questions"),
    ("eval questions refine", "--questions"),
    ("eval leak", "questions"),
    ("eval redteam", "questions"),
    ("eval judge agreement", "--questions"),
    ("eval score checklist", "--questions"),
    ("data export", "--input"),
]


@pytest.mark.parametrize(("command", "name"), CALLERS)
def test_the_command_exits_2_naming_the_file_before_any_model_call(command, name, tmp_path, monkeypatch):
    param = next(p for p in faults.path_params()[command] if p.name == name)
    monkeypatch.setitem(faults.GOOD_CONTENT, (command, name), RECORD % DEEP)

    result = on_a_small_stack(lambda: faults.run(command, None, param))

    assert result.code == 2
    assert "Traceback" not in result.err and "RecursionError" not in result.err
    assert result.path in result.err
    assert any(reason in result.err for reason in DEPTH_REASONS)
    assert result.calls == 0
