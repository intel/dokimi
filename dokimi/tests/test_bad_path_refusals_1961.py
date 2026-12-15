# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1961: what the bad-path contract found once its good values were files the commands open.

`--upstream` of `catalog check` and `catalog provenance` naming a directory git cannot enter, and `-o` of
`eval import` naming a directory, are refusals naming the path (exit 2), never a traceback (exit 5).
"""

from __future__ import annotations

import json

import pytest

from dokimi.cli import build_parser
from dokimi.external.upstream import load_checkout
from tests.cli_faults import MODES_ENFORCED
from tests.cli_refusal import refusal

EVALS = {"skill_name": "x", "evals": [{"id": 1, "prompt": "p", "expectations": ["e"]}]}


@pytest.mark.skipif(not MODES_ENFORCED, reason="mode 000 does not refuse a read here (root, or a file system without modes)")
@pytest.mark.parametrize("command", ["check", "provenance"])
def test_a_catalog_upstream_directory_that_cannot_be_entered_is_refused_naming_it(tmp_path, command):
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    (tmp_path / "skills").mkdir()
    upstream.chmod(0)
    try:
        args = build_parser().parse_args(["catalog", command, "--root", str(tmp_path / "skills"), "--upstream", str(upstream)])
        with refusal() as outcome:
            args.func(args)
    finally:
        upstream.chmod(0o700)
    assert outcome.code == 2
    assert f"cannot read {upstream}: Permission denied\n" in outcome.err and "Traceback" not in outcome.err


def test_eval_import_refuses_an_output_that_is_a_directory(tmp_path):
    source = tmp_path / "evals.json"
    source.write_text(json.dumps(EVALS), encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    args = build_parser().parse_args(["eval", "import", str(source), "-o", str(out)])
    with refusal() as outcome:
        args.func(args)
    assert outcome.code == 2
    assert f"cannot write {out}: " in outcome.err and "Traceback" not in outcome.err
    assert "[Errno" not in outcome.err


def test_eval_import_writes_the_questions_it_read(tmp_path):
    source = tmp_path / "evals.json"
    source.write_text(json.dumps(EVALS), encoding="utf-8")
    out = tmp_path / "questions.json"
    args = build_parser().parse_args(["eval", "import", str(source), "-o", str(out)])
    with refusal() as outcome:
        args.func(args)
    assert outcome.code == 0
    assert [q["question"] for q in json.loads(out.read_text(encoding="utf-8"))["questions"]] == ["p"]


def test_a_missing_git_is_not_blamed_on_the_upstream_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "no-bin"))
    with pytest.raises(FileNotFoundError):
        load_checkout(tmp_path, 0)


def test_questions_generate_refuses_an_unknown_doc_source(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    personas = tmp_path / "personas.json"
    personas.write_text(json.dumps({"personas": [{"id": "p1", "name": "dev", "skill_level": "beginner"}]}), encoding="utf-8")
    args = build_parser().parse_args(["eval", "questions", "generate", "--product", "p", "--personas", str(personas),
                                      "--doc-source", str(tmp_path)])
    with refusal() as outcome:
        args.func(args)
    assert outcome.code == 2
    assert "Unknown --doc-source format" in outcome.err and "Traceback" not in outcome.err
