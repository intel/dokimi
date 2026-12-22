# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2055 and #2082: a reader that takes a stamped artifact enforces the schema its stamp names, before any model call.

The matrix has one row per (command, parameter, variant), run through the bad-path harness (``tests/cli_faults.py``)
with the model faked through ``llm.use_adapter``. Two kinds of input:

- *a stamped artifact that lacks a key its schema requires*: every top-level ``required`` key of ``novelty_atoms.v1``,
  ``novelty.v1``, ``questions.v1`` and ``arms.v1`` (and the two keys ``arms.v1`` requires of a file that holds
  ``evaluations``), removed from the harness's good file of each parameter that reads that kind. ``schema_version``
  itself is left out: a file without its stamp names no schema, and its reader reads it as it reads a file written
  before the stamp (``test_a_file_without_a_stamp_is_read_by_its_reader_as_before``).
- *a question record that is not an object*: a string, a number, a boolean, ``null`` and a list, as the first record and
  as a later one.

Each row ends in exit 2 naming the parameter, the file and the key, with no model call and nothing written
(docs/quickstart.md, "Exit codes": a malformed input file exits 2).
"""

from __future__ import annotations

import argparse
import json
from functools import cache
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from dokimi import artifacts
from dokimi.commands.novelty_ground import cmd_novelty_ground
from tests import cli_faults as faults
from tests.cli_faults import Case, Result

PARAMS = faults.path_params()
SCHEMAS = Path(artifacts.__file__).parent / "schemas"
FIXTURES = Path(__file__).parent / "fixtures" / "artifacts"

# (command, parameter, kind of the artifact the good file of the parameter is)
READERS = [
    ("content novelty ground", "--atoms", "novelty_atoms"),
    ("content novelty retest", "--baseline", "novelty"),
    ("content novelty retest", "--retest", "novelty"),
    ("eval questions analyze", "--questions", "questions"),
    ("eval questions review", "--questions", "questions"),
    ("eval judge agreement", "--answers", "arms"),
    ("eval score checklist", "--answers", "arms"),
]
# keys the schema requires of a file that holds `evaluations`, by its `allOf`, not by its top-level `required`
CONDITIONAL = {"arms": ["judge_model", "judge_provider"]}
# refused before this change, by a check of the reader that names the file but not the parameter
OWN_MESSAGE = {("content novelty retest", "artifact")}


def good_doc(command: str, option: str) -> dict[str, Any]:
    return json.loads(faults.GOOD_CONTENT[(command, option)])


def required_keys(command: str, option: str, kind: str) -> list[str]:
    """The top-level ``required`` keys of the schema the good file of ``option`` names, its stamp aside, and the conditional ones."""
    stamp = good_doc(command, option)["schema_version"]
    schema = json.loads((SCHEMAS / f"{stamp}.json").read_text(encoding="utf-8"))
    return [k for k in schema["required"] if k != "schema_version"] + CONDITIONAL.get(kind, [])


def param_of(command: str, option: str) -> faults.Param:
    return next(p for p in PARAMS[command] if p.name == option)


def run_with(command: str, option: str, doc: Any) -> Result:
    """``command`` with ``doc`` as the file ``option`` reads, the way ``tests/test_cli_wrong_shape.py`` gives a variant."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(faults._CONTENT, "shape", (json.dumps(doc).encode(), False))
        return faults.run(command, Case(param_of(command, option), "shape", True))


@cache
def good_run(command: str, option: str) -> Result:
    return faults.run(command, None, param_of(command, option))


def without(doc: dict[str, Any], key: str) -> dict[str, Any]:
    return {k: v for k, v in doc.items() if k != key}


def assert_refused_clean(result: Result) -> None:
    """Exit 2, no model call (the harness's adapter counts them), nothing written."""
    assert result.code == 2, f"exit {result.code}: {result.err[-300:]}"
    assert result.calls == 0
    assert result.left == []


# ---- A stamped artifact that lacks a key its schema requires ----------------------------------------------------


@pytest.mark.parametrize(("command", "option", "kind"), READERS, ids=[f"{c} {o}" for c, o, _ in READERS])
def test_the_good_file_of_each_reader_is_a_stamped_artifact_the_command_accepts(command, option, kind):
    """The control of the matrix: the good file carries a stamp of its kind and exits 0, so a refusal below is its missing key's."""
    doc = good_doc(command, option)
    assert doc["schema_version"] in (artifacts.SCHEMA_VERSIONS[kind], *artifacts.SUPERSEDED_VERSIONS.get(kind, ()))
    assert all(key in doc for key in required_keys(command, option, kind))
    assert good_run(command, option).code == 0


CASES = [(c, o, k, key) for c, o, k in READERS for key in required_keys(c, o, k)]


@pytest.mark.parametrize(("command", "option", "kind", "key"), CASES,
                         ids=[f"{c} {o} drop {key}" for c, o, _, key in CASES])
def test_a_stamped_file_without_a_required_key_is_refused_before_any_call(command, option, kind, key):
    """#2055: exit 2 naming the parameter, the file and the key, as `scan choice --answer-key` refuses its file."""
    result = run_with(command, option, without(good_doc(command, option), key))
    assert_refused_clean(result)
    if (command, key) in OWN_MESSAGE:
        assert result.path in result.err
        return
    assert f"{option} {result.path} is not a valid {kind} artifact" in result.err
    assert f"'{key}' is a required property" in result.err


@pytest.mark.parametrize("command", ["eval questions analyze", "eval questions review"])
def test_a_questions_v2_file_without_questions_is_refused_too(command):
    """#2055: the current version of the kind is held to its schema as the superseded one the harness's file names."""
    doc = json.loads((FIXTURES / "questions.v2.json").read_text(encoding="utf-8"))
    assert run_with(command, "--questions", doc).code == 0
    result = run_with(command, "--questions", without(doc, "questions"))
    assert_refused_clean(result)
    assert f"--questions {result.path} is not a valid questions artifact" in result.err
    assert "'questions' is a required property" in result.err


def test_a_stamped_atoms_file_that_ground_wrote_can_be_grounded_again(tmp_path, capsys):
    """The default `--out` is the atoms file itself: the `meta` that `ground` adds to an atom is part of `novelty_atoms.v1`, so the second run refreshes the snapshot."""
    doc = good_doc("content novelty ground", "--atoms")
    doc["atoms"][0]["statement"] = "run git --verbose to see more"
    atoms = tmp_path / "atoms.json"
    atoms.write_text(json.dumps(doc), encoding="utf-8")
    args = argparse.Namespace(tool=["git"], header=None, shared_lib=None, prefix=None, tool_version=None,
                              atoms=str(atoms), out=None)
    with mock.patch("dokimi.novelty.grounding.help_text", return_value="  --verbose  be verbose\n"):
        cmd_novelty_ground(args)
        first = json.loads(atoms.read_text(encoding="utf-8"))
        cmd_novelty_ground(args)
    assert first["atoms"][0]["meta"]["grading"]["checks"]
    assert json.loads(atoms.read_text(encoding="utf-8")) == first
    assert "1 of" in capsys.readouterr().err


# ---- The readers #2055 left (#2220) ------------------------------------------------------------------------------

ARMS_RUN = json.loads(faults._plugin_run("none"))  # an arms run with its evaluations: one question, two arms, both scored
BINARY_RUN = artifacts.stamp("arms", {  # the binary context/baseline answers `eval score` reads, in an `arms.v1` file
    "library_name": "demo", "model": "m", "provider": "openai", "arms": ["with_docs", "without_docs"],
    "answers": [{"question_id": "q1", "question_text": "How do I install the library?",
                 "with_docs": {"answer": "pip install demo from the docs",
                               "retrieved_docs": [{"source": "README.md", "snippet": "pip install demo"}]},
                 "without_docs": {"answer": "unsure"}}]})
ATOMS_RUN = json.loads((FIXTURES / "novelty_atoms.v1.json").read_text(encoding="utf-8"))
NOVELTY_RUN = json.loads((FIXTURES / "novelty.v1.json").read_text(encoding="utf-8"))
NOVELTY_RUN["paired"]["lenient"].update(added=0.75, degraded=0.25)  # a finding for `report opportunities` to rank
# (command, parameter, kind, the stamped file the parameter reads, what the command prints once it has worked on it)
STAMPED = [
    ("content novelty view", "--atoms", "novelty_atoms", ATOMS_RUN, "Saved annotated view"),
    ("content novelty probe", "--atoms", "novelty_atoms", ATOMS_RUN, "Saved 4 probe runs"),
    ("content shorten", "--atoms", "novelty_atoms", ATOMS_RUN, "greedy_value"),
    ("eval headroom", "arms", "arms", ARMS_RUN, "1 items; no-skill arm 'baseline'"),
    ("eval score grounding", "--answers", "arms", BINARY_RUN, "Grounding over 1 context-arm answers"),
    ("eval score panel", "--answers", "arms", BINARY_RUN, "Panel score (context arm): 80.0/100"),
    ("eval score pointwise", "--answers", "arms", BINARY_RUN, "Average delta:    0.0"),
    ("report model-compare", "--regular-runs", "arms", ARMS_RUN, "Report written"),
    ("report model-compare", "--golden-runs", "arms", ARMS_RUN, "Report written"),
    ("report opportunities", "inputs", "novelty", NOVELTY_RUN, "1 degraded paired probes"),
]
UNFLAGGED = {"arms", "inputs"}  # operands: the refusal leads with the file
STAMPED_IDS = [f"{c} {o}" for c, o, *_ in STAMPED]


def required_of(kind: str, doc: dict[str, Any]) -> list[str]:
    """The top-level ``required`` keys of the schema ``doc`` is stamped with, its stamp aside, and the conditional ones ``doc`` triggers."""
    schema = json.loads((SCHEMAS / f"{doc['schema_version']}.json").read_text(encoding="utf-8"))
    return [k for k in schema["required"] if k != "schema_version"] + (CONDITIONAL.get(kind, []) if "evaluations" in doc else [])


@pytest.mark.parametrize(("command", "option", "kind", "doc", "shows"), STAMPED, ids=STAMPED_IDS)
def test_the_stamped_file_of_each_remaining_reader_is_one_its_command_works_on(command, option, kind, doc, shows):
    """The control of the rows below: the intact file exits 0 after reading an item, and after a model call where the command makes one."""
    assert doc["schema_version"] == artifacts.SCHEMA_VERSIONS[kind]
    artifacts.checked_if_stamped(kind, doc, "x.json")
    result = run_with(command, option, doc)
    assert result.code == 0, result.err[-300:]
    assert shows in result.out
    assert (result.calls > 0) == (command in {"content novelty probe", "eval score panel", "eval score pointwise"})


STAMPED_CASES = [(c, o, k, d, key) for c, o, k, d, _ in STAMPED for key in required_of(k, d)]


@pytest.mark.parametrize(("command", "option", "kind", "doc", "key"), STAMPED_CASES,
                         ids=[f"{c} {o} drop {key}" for c, o, _, _, key in STAMPED_CASES])
def test_a_stamped_file_without_a_required_key_is_refused_at_the_remaining_readers(command, option, kind, doc, key):
    """#2220: exit 2 naming the parameter, the file and the key, before any call, as the seven readers of #2055 refuse it."""
    result = run_with(command, option, without(doc, key))
    assert_refused_clean(result)
    flag = "" if option in UNFLAGGED else option + " "
    assert f"{flag}{result.path} is not a valid {kind} artifact" in result.err
    assert f"'{key}' is a required property" in result.err


# ---- A file without its stamp ------------------------------------------------------------------------------------


def test_a_file_without_a_stamp_is_read_by_its_reader_as_before():
    """#2055: an atoms file `content novelty atoms` writes has no `schema_version`, so `ground` reads it as an atoms file, not as `novelty_atoms.v1`."""
    result = run_with("content novelty ground", "--atoms", {"atoms": [{"statement": "s"}]})
    assert result.code == 0 and result.calls == 0
    assert "0 of 1 atoms got a veto check" in result.err


def test_eval_questions_review_still_reads_a_plain_object_as_its_values():
    """#2055: `_panel_questions` documents a plain object read as its values; only a file with a stamp is the artifact it names."""
    result = run_with("eval questions review", "--questions", {"library": "demo", "note": "n"})
    assert result.code == 0
    assert "Panel review: 2 questions" in result.out
    assert result.calls == 6


# ---- A question record that is not an object ---------------------------------------------------------------------

NOT_OBJECTS = [("a string", "x", "a string"), ("a number", 7, "a number"), ("a boolean", True, "a boolean"),
               ("null", None, "null"), ("a list", [1], "an array")]
QUESTION_FILES = [("eval score checklist", "--questions"), ("eval judge agreement", "--questions"),
                  ("eval judge agreement", "--checklist")]
RECORD_CASES = [(c, o, label, value, said, where) for c, o in QUESTION_FILES
                for label, value, said in NOT_OBJECTS for where in ("first", "later")]


@pytest.mark.parametrize(("command", "option", "label", "value", "said", "where"), RECORD_CASES,
                         ids=[f"{c} {o} {label} {where}" for c, o, label, _, _, where in RECORD_CASES])
def test_a_question_record_that_is_not_an_object_is_refused_naming_its_index(command, option, label, value, said, where):
    """#2082: exit 2 naming the file and the index, before any call, at `--questions` (with `--grounded` for agreement) and at a `--checklist` result."""
    doc = good_doc(command, option)
    records = list(doc["questions"])
    index = 0 if where == "first" else len(records)
    if where == "first":
        records[0] = value
    else:
        records.append(value)
    result = run_with(command, option, {**doc, "questions": records})
    assert_refused_clean(result)
    assert result.path in result.err
    if option == "--questions":
        assert f"Error: --questions {result.path}: question {index} is {said}, not an object\n" in result.err  # named once
    else:
        assert f"questions[{index}] is not a checklist question" in result.err


# ---- The helper --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("data", [
    [{"questions": []}], "text", 3, None, {"questions": 5}, {"schema_version": "answers.v1"},
    {"schema_version": ["questions.v2"]}, {"schema_version": None},
], ids=["list", "string", "number", "null", "unstamped", "other-kind", "unhashable-stamp", "null-stamp"])
def test_a_value_that_does_not_carry_a_stamp_of_the_kind_is_returned_as_it_is(data):
    """#2055: only a stamp of the kind (current or superseded) makes the reader hold the file to the schema."""
    assert artifacts.checked_if_stamped("questions", data, "q.json", flag="--questions") is data


@pytest.mark.parametrize("stamp", ["questions.v1", "questions.v2"])
def test_a_stamped_file_that_fails_its_schema_is_an_input_error_naming_the_option_and_the_file(stamp):
    """#2055: the current and the superseded stamp are held to their schema; the message leads with the option and the path."""
    with pytest.raises(artifacts.InputError) as caught:
        artifacts.checked_if_stamped("questions", {"schema_version": stamp}, "q.json", flag="--questions")
    assert str(caught.value).startswith("--questions q.json is not a valid questions artifact: ")
    assert "'questions' is a required property" in str(caught.value)


def test_without_an_option_the_message_leads_with_the_file():
    """#2055: a caller with no option to name (a library call) gets the file first, with no stray space."""
    with pytest.raises(artifacts.InputError) as caught:
        artifacts.checked_if_stamped("questions", {"schema_version": "questions.v2"}, "q.json")
    assert str(caught.value).startswith("q.json is not a valid questions artifact: ")


def test_a_valid_stamped_file_is_returned_as_it_is():
    doc = json.loads((FIXTURES / "questions.v2.json").read_text(encoding="utf-8"))
    assert artifacts.checked_if_stamped("questions", doc, "q.json", flag="--questions") is doc
