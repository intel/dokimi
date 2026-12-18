# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1989: `subjects run` reads each questions file of the suite before it opens a run directory.

The input is a file a descriptor names (`suite.questions`). Tested: missing, a directory, unreadable, a dangling
link, empty, invalid UTF-8, JSON that is cut off, and a JSON value of the wrong type. Left out: a device (a path
that is no regular file), since `refuse_device` has its own tests (#504) and the reader is the one `arms run` uses;
a file that is valid JSON but holds an invalid question record, which `arms run` refuses with its own tests.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from tests.cli_faults import MODES_ENFORCED
from tests.cli_refusal import refusal


def _descriptor(tmp_path: Path, questions: list[str]) -> Path:
    (tmp_path / "docs").mkdir(exist_ok=True)
    path = tmp_path / "subject.toml"
    path.write_text('[subject]\nid = "s"\nkind = "doc-source"\nref = "local:docs"\n'
                    f'[suite]\nproducts = ["a", "b"]\nquestions = {json.dumps(questions)}\n', encoding="utf-8")
    return path


def _bad_file(tmp_path: Path, shape: str) -> Path:
    path = tmp_path / "q.json"
    if shape == "directory":
        path.mkdir()
    elif shape == "dangling-link":
        path.symlink_to(tmp_path / "nowhere.json")
    elif shape == "unreadable":
        path.write_text("[]", encoding="utf-8")
        path.chmod(0)
    elif shape == "empty":
        path.write_bytes(b"")
    elif shape == "invalid-utf8":
        path.write_bytes(b'[{"question": "\xff\xfe"}]')
    elif shape == "cut-off":
        path.write_text('{"questions": [{"id": "q1", "question": "Why', encoding="utf-8")
    elif shape == "wrong-type":
        path.write_text('"questions"', encoding="utf-8")
    elif shape == "wrong-member":
        path.write_text('{"questions": {"q1": "Why?"}}', encoding="utf-8")
    return path


SHAPES = [
    "missing", "directory", "dangling-link", "empty", "invalid-utf8", "cut-off", "wrong-type", "wrong-member",
    pytest.param("unreadable", marks=pytest.mark.skipif(
        not MODES_ENFORCED, reason="mode 000 does not refuse a read here (root, or a file system without modes)")),
]


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("shared", [True, False], ids=["shared", "per-product"])
def test_a_questions_file_that_cannot_be_read_exits_2_and_makes_no_run_directory(tmp_path, monkeypatch, shape, shared):
    bad = _bad_file(tmp_path, shape)
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"questions": [{"id": "q1", "question": "Why?"}]}), encoding="utf-8")
    descriptor = _descriptor(tmp_path, ["q.json"] if shared else ["good.json", "q.json"])
    monkeypatch.chdir(tmp_path)
    args = build_parser().parse_args(["subjects", "run", str(descriptor), "--out-dir", str(tmp_path / "run")])
    try:
        with refusal() as out:
            args.func(args)
    finally:
        if shape == "unreadable":
            bad.chmod(0o600)

    assert out.code == 2 and "Traceback" not in out.err
    assert len(out.err.splitlines()) == 1 and out.err.startswith("Error: "), out.err
    assert "q.json" in out.err
    assert not (tmp_path / "run").exists() and not (tmp_path / "results").exists()


def test_a_missing_questions_file_is_named_with_its_flag(tmp_path, monkeypatch):
    descriptor = _descriptor(tmp_path, ["q.json"])
    monkeypatch.chdir(tmp_path)
    args = build_parser().parse_args(["subjects", "run", str(descriptor), "--out-dir", str(tmp_path / "run")])
    with refusal() as out:
        args.func(args)

    assert out.err == "Error: --questions q.json: No such file or directory\n"


def test_a_trigger_set_in_suite_questions_gets_the_conversion_hint_of_arms_run(tmp_path, monkeypatch):
    descriptor = _descriptor(tmp_path, ["q.json"])
    (tmp_path / "q.json").write_text('[{"query": "how do I x", "should_trigger": true}]', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    args = build_parser().parse_args(["subjects", "run", str(descriptor), "--out-dir", str(tmp_path / "run")])
    with refusal() as out:
        args.func(args)

    assert out.code == 2 and "dokimi eval triggers generate --catalog" in out.err and "--format questions" in out.err
    assert not (tmp_path / "run").exists()


def test_a_questions_file_shared_by_the_products_is_read_once(tmp_path, monkeypatch):
    import dokimi.questions.artifact as artifact
    from dokimi.commands.subjects import _run_plan
    from dokimi.subjects import load_subject

    (tmp_path / "q.json").write_text(json.dumps([{"id": "q1", "question": "Why?"}]), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    read: list[str] = []
    real = artifact.load_questions
    monkeypatch.setattr(artifact, "load_questions", lambda path, **kw: read.append(str(path)) or real(path, **kw))
    descriptor = _descriptor(tmp_path, ["q.json"])
    args = build_parser().parse_args(["subjects", "run", str(descriptor)])

    assert _run_plan(load_subject(descriptor), args) == ("baseline", ["q.json", "q.json"])
    assert read == ["q.json"]
