# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`skill novelty probe --out` that cannot be written exits 2 before any answer or judge call (#1621).

The path was first used after every paid call, so a directory or an unwritable parent ended in a
traceback (exit 5) once the run had paid for its answers. docs/quickstart.md ("Exit codes") makes it exit 2.
"""

from __future__ import annotations

import json

import pytest

from dokimi.cli import build_parser
from dokimi.novelty import cost as novelty_cost
from tests.cli_faults import MODES_ENFORCED
from tests.cli_refusal import refusal

ROWS = [{"statement": "Some.", "question": "What?", "answer": "Text.", "kind": "contract", "span_ids": ["s0002"]}]


@pytest.fixture
def model_calls(monkeypatch):
    """The prompts every model client received; the transport answers an extraction and a verdict."""
    prompts: list[str] = []

    def transport(prompt, system=None):
        prompts.append(prompt)
        if "Extract the checkable knowledge" in prompt:
            return json.dumps(ROWS), None
        return json.dumps({"verdict": "supported"}), None

    real = novelty_cost.client

    def client(model, provider, role, args):
        built = real(model, provider, role, args)
        built.transport = transport
        return built

    monkeypatch.setattr(novelty_cost, "client", client)
    return prompts


@pytest.fixture
def probe_argv(tmp_path, model_calls):
    """The argv of a probe over a saved atoms file, without its --out; the saving run's calls are not counted."""
    skill = tmp_path / "s" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: s\ndescription: d\n---\n\n# H\n\nSome text.\n", encoding="utf-8")
    atoms = tmp_path / "atoms.json"
    args = build_parser().parse_args(["content", "novelty", "atoms", "--artifact", f"skill:{skill}", "--out", str(atoms)])
    args.func(args)
    model_calls.clear()
    return ["content", "novelty", "probe", "--artifact", f"skill:{skill}", "--atoms", str(atoms),
            "--no-paraphrase", "--no-reversal"]


def _probe(argv, out):
    with refusal() as outcome:
        args = build_parser().parse_args([*argv, "--out", str(out)])
        args.func(args)
    return outcome


def test_an_out_that_is_a_directory_is_refused_before_any_model_call(tmp_path, probe_argv, model_calls):
    out = tmp_path / "out-dir"
    out.mkdir()
    outcome = _probe(probe_argv, out)
    assert outcome.code == 2 and f"cannot write {out}" in outcome.err and "Traceback" not in outcome.err
    assert model_calls == []


@pytest.mark.skipif(not MODES_ENFORCED, reason="mode bits are not enforced here")
def test_an_out_under_a_read_only_parent_is_refused_before_any_model_call(tmp_path, probe_argv, model_calls):
    parent = tmp_path / "ro"
    parent.mkdir()
    parent.chmod(0o500)
    out = parent / "probes.json"
    try:
        outcome = _probe(probe_argv, out)
    finally:
        parent.chmod(0o700)
    assert outcome.code == 2 and f"cannot write {out}" in outcome.err and "Traceback" not in outcome.err
    assert model_calls == []


@pytest.mark.skipif(not MODES_ENFORCED, reason="mode bits are not enforced here")
def test_an_existing_read_only_out_is_refused_before_any_model_call(tmp_path, probe_argv, model_calls):
    out = tmp_path / "probes.json"
    out.write_text("{}", encoding="utf-8")
    out.chmod(0o444)
    outcome = _probe(probe_argv, out)
    assert outcome.code == 2 and f"cannot write {out}" in outcome.err and "Traceback" not in outcome.err
    assert model_calls == []
    assert out.read_text(encoding="utf-8") == "{}"


@pytest.mark.skipif(not MODES_ENFORCED, reason="mode bits are not enforced here")
def test_a_writable_out_in_a_directory_that_takes_no_sidecar_is_refused_before_any_model_call(tmp_path, probe_argv, model_calls):
    parent = tmp_path / "ro"
    parent.mkdir()
    out = parent / "probes.json"
    out.write_text("{}", encoding="utf-8")
    parent.chmod(0o500)  # the record could be written in place, but a capped run's probes.partial.json could not be created
    try:
        outcome = _probe(probe_argv, out)
    finally:
        parent.chmod(0o700)
    assert outcome.code == 2 and f"cannot write {parent / 'probes.partial.json'}" in outcome.err and "Traceback" not in outcome.err
    assert model_calls == []
    assert out.read_text(encoding="utf-8") == "{}"


def test_a_writable_out_still_receives_the_probe_record(tmp_path, probe_argv, model_calls):
    out = tmp_path / "made" / "probes.json"
    outcome = _probe(probe_argv, out)
    assert outcome.code == 0 and f"probe runs: {out}" in outcome.out
    assert json.loads(out.read_text(encoding="utf-8"))["paired"] and model_calls
    assert {p.name for p in out.parent.iterdir()} == {"probes.json"}  # the writability probe left nothing behind


def test_a_self_judge_refusal_creates_no_out_directory(tmp_path, probe_argv, model_calls):
    out = tmp_path / "new" / "sub" / "probes.json"
    outcome = _probe([*probe_argv, "--model", "openai/gpt-x", "--judge", "openai/gpt-x"], out)
    assert outcome.code == 2 and "is the answering model" in outcome.err and model_calls == []
    assert not (tmp_path / "new").exists()  # a refusal leaves nothing behind (tests/test_cli_fault_contract.py)
