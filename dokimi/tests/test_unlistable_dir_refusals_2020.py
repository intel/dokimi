# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2020: a directory that cannot be listed is a bad invocation (exit 2) that names it, on every Python version.

`catalog provenance --root`, `benchmark preflight --questions-root` and `catalog novelty ROOT` ended in a
`PermissionError` traceback (exit 5) before Python 3.14, where ``Path.is_file()`` under such a directory raises, or
swept it as an error row (exit 1). docs/quickstart.md ("Exit codes") gives an unreadable input exit 2.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path

import pytest

from dokimi import files
from dokimi.cli import build_parser
from tests.cli_faults import MODES_ENFORCED
from tests.cli_refusal import refusal

pytestmark = pytest.mark.skipif(not MODES_ENFORCED, reason="mode 000 does not refuse a read here (root, or a file system without modes)")


@contextmanager
def _mode(path: Path, mode: int):
    path.chmod(mode)
    try:
        yield path
    finally:
        path.chmod(0o700)


def _run(*argv: str):
    args = build_parser().parse_args(list(argv))
    with refusal() as outcome:
        args.func(args)
    return outcome


def test_a_directory_that_cannot_be_listed_or_searched_says_so_and_the_others_say_nothing(tmp_path):
    """The helper the three commands share: mode 000 cannot be listed, mode 444 can be listed but not searched."""
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "file").write_text("x", encoding="utf-8")
    assert files.unlistable(root) is None
    assert files.unlistable(tmp_path / "missing") is None and files.unlistable(tmp_path / "file") is None
    with _mode(root, 0):
        assert files.unlistable(root) == "cannot be listed (Permission denied)"
        with pytest.raises(files.InputError, match=rf"^--root: {root} cannot be listed \(Permission denied\)$"):
            files.refuse_unlistable_dir(root, "--root")
    with _mode(root, 0o444):
        assert files.unlistable(root) == "cannot be searched (Permission denied)"


@pytest.mark.parametrize("mode", [0, 0o444])
def test_catalog_provenance_refuses_a_root_it_cannot_list_naming_it(tmp_path, mode):
    root, manifest = tmp_path / "root", tmp_path / "u.json"
    root.mkdir()
    manifest.write_text('{"schema":"dokimi.upstream.v1","name":"u","skills":[]}', encoding="utf-8")
    with _mode(root, mode):
        outcome = _run("catalog", "provenance", "--root", str(root), "--upstream-manifest", str(manifest))
    assert outcome.code == 2
    assert f"--root: {root} cannot be " in outcome.err and "(Permission denied)" in outcome.err and "Traceback" not in outcome.err


@pytest.mark.parametrize("mode", [0, 0o444])
def test_benchmark_preflight_refuses_a_questions_root_it_cannot_list_naming_it(tmp_path, monkeypatch, mode):
    monkeypatch.chdir(tmp_path)
    registry, questions = tmp_path / "registry.json", tmp_path / "qroot"
    registry.write_text(json.dumps({"products": {"y": {"name": "y"}}}), encoding="utf-8")
    questions.mkdir()
    (questions / "y_golden.json").write_text(json.dumps({"questions": [{"id": "q1", "question": "p"}]}), encoding="utf-8")
    with _mode(questions, mode):
        outcome = _run("benchmark", "preflight", "--library", "y", "--registry", str(registry),
                       "--questions-root", str(questions))
    assert outcome.code == 2
    assert f"--questions-root: {questions} cannot be " in outcome.err and "Traceback" not in outcome.err
    assert outcome.err.count(str(questions)) == 1, "one refusal for one cause"


def test_catalog_novelty_refuses_a_root_it_cannot_list_before_making_the_output_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "root"
    root.mkdir()
    with _mode(root, 0):
        outcome = _run("catalog", "novelty", str(root), "--out-dir", str(tmp_path / "out"), "--max-usd", "1")
    assert outcome.code == 2
    assert f"ROOT: {root} cannot be listed (Permission denied)" in outcome.err
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("command", ["provenance", "novelty"])
def test_a_root_under_a_parent_that_cannot_be_searched_is_refused_naming_it(tmp_path, monkeypatch, command):
    """``root.is_dir()`` raises there before Python 3.14, so the refusal comes first."""
    monkeypatch.chdir(tmp_path)
    parent = tmp_path / "p"
    root = parent / "r"
    root.mkdir(parents=True)
    manifest = tmp_path / "u.json"
    manifest.write_text('{"schema":"dokimi.upstream.v1","name":"u","skills":[]}', encoding="utf-8")
    argv = (["catalog", "provenance", "--root", str(root), "--upstream-manifest", str(manifest)] if command == "provenance"
            else ["catalog", "novelty", str(root), "--out-dir", str(tmp_path / "out"), "--max-usd", "1"])
    with _mode(parent, 0o600):
        outcome = _run(*argv)
    assert outcome.code == 2
    flag = "--root" if command == "provenance" else "ROOT"
    assert f"{flag}: {root} cannot be listed (Permission denied)" in outcome.err and "Traceback" not in outcome.err
