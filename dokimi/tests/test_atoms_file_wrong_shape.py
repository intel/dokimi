# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""An atoms file that parses and holds a wrong value is refused with exit 2, before any model call (#2038).

docs/quickstart.md ("Exit codes"): a malformed input file exits 2. `content novelty probe` read `saved["atoms"]` only
when it wrote the record, so `{}` ended in `KeyError: 'atoms'` (exit 5) after the run.
"""

from __future__ import annotations

import argparse
import json

import pytest

from dokimi.cli import build_parser
from dokimi.commands.novelty_atoms_file import sampling_record
from dokimi.files import InputError
from dokimi.novelty import cost as novelty_cost
from dokimi.novelty.atoms import load_atoms_record
from tests.cli_refusal import refusal

ATOM = {"id": "a1", "statement": "Some.", "question": "What?", "answer": "Text.", "kind": "contract",
        "span_ids": ["s0001"]}
SPAN = {"id": "s0001", "kind": "paragraph", "text": "Some text.", "start": 0, "end": 10}
WRONG_ATOMS = {"a key left out": None, "null": {"atoms": None}, "a string": {"atoms": "x"}, "a number": {"atoms": 3},
               "an object": {"atoms": {"a1": ATOM}}, "a list of numbers": {"atoms": [1]},
               "an atom without its statement": {"atoms": [{"id": "a1"}]},
               "an atom whose statement is a number": {"atoms": [{"statement": 3}]}}


def _doc(shape: dict | None, **rest) -> dict:
    return {**(shape or {}), **rest}


@pytest.mark.parametrize("case", list(WRONG_ATOMS))
def test_load_atoms_record_refuses_a_file_without_a_usable_atoms_list(case, tmp_path):
    path = tmp_path / "atoms.json"
    path.write_text(json.dumps(_doc(WRONG_ATOMS[case], spans=[SPAN])), encoding="utf-8")

    with pytest.raises(InputError) as exc:
        load_atoms_record(path)

    assert str(exc.value).startswith(f"{path} is not a valid atoms file: ")


def test_a_file_without_atoms_is_refused_naming_the_file_and_the_key(tmp_path):
    path = tmp_path / "atoms.json"
    path.write_text("{}", encoding="utf-8")

    with pytest.raises(InputError) as exc:
        load_atoms_record(path)

    assert str(exc.value) == f"{path} is not a valid atoms file: 'atoms' is not a list of objects"


@pytest.mark.parametrize("doc", [[], "x", 3, None])
def test_a_file_that_is_not_an_object_is_refused(doc, tmp_path):
    path = tmp_path / "atoms.json"
    path.write_text(json.dumps(doc), encoding="utf-8")

    with pytest.raises(InputError, match="is not a valid atoms file: the file holds"):
        load_atoms_record(path)


def test_an_empty_atoms_list_is_a_file_that_holds_no_atoms_and_still_loads(tmp_path):
    path = tmp_path / "atoms.json"
    path.write_text(json.dumps({"atoms": []}), encoding="utf-8")

    atoms, spans, saved = load_atoms_record(path)

    assert (atoms, spans) == ([], [])
    assert sampling_record(argparse.Namespace(all_atoms=False), atoms, saved) == {"atoms": 0, "of": 0, "all_atoms": False}


@pytest.fixture
def model_calls(monkeypatch):
    """The prompts every model client received."""
    prompts: list[str] = []

    def transport(prompt, system=None):
        prompts.append(prompt)
        return json.dumps({"verdict": "supported"}), None

    real = novelty_cost.client

    def client(model, provider, role, args):
        built = real(model, provider, role, args)
        built.transport = transport
        return built

    monkeypatch.setattr(novelty_cost, "client", client)
    return prompts


@pytest.mark.parametrize("command", ["probe", "shorten"])
@pytest.mark.parametrize("case", ["a key left out", "null", "a list of numbers"])
def test_the_command_exits_2_naming_the_file_before_any_model_call(command, case, tmp_path, model_calls):
    skill = tmp_path / "s" / "SKILL.md"
    skill.parent.mkdir()
    skill.write_text("---\nname: s\ndescription: d\n---\n\n# H\n\nSome text.\n", encoding="utf-8")
    atoms = tmp_path / "atoms.json"
    atoms.write_text(json.dumps(_doc(WRONG_ATOMS[case], spans=[SPAN])), encoding="utf-8")
    out = tmp_path / "out" / "result.json"

    with refusal() as outcome:
        args = build_parser().parse_args(["content", *(["novelty"] if command == "probe" else []), command,
                                          "--artifact", f"skill:{skill}", "--atoms", str(atoms),
                                          "--out", str(out), "--model", "openai/m"])
        args.func(args)

    assert outcome.code == 2
    assert f"Error: {atoms} is not a valid atoms file: " in outcome.err
    assert "Traceback" not in outcome.err
    assert model_calls == []
    assert not out.parent.exists()
