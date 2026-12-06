# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1508: a session's ``subagents`` directory that cannot be listed is an error naming it, not no subagents."""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path

import pytest

from dokimi.commands.context import _read_sessions
from dokimi.context.session_log import SessionError, read_session_tree, subagent_files
from tests.test_context_prefilter import _prompt, _tool, _write


@contextmanager
def unlistable(path: Path):
    """``path`` at mode 111 for the block: a process that is not root cannot list it."""
    path.chmod(0o111)
    try:
        try:
            os.listdir(path)
        except PermissionError:
            yield
        else:
            pytest.skip("this process lists a mode 111 directory (root)")
    finally:
        path.chmod(0o700)


@pytest.fixture
def log(tmp_path: Path) -> Path:
    _write(tmp_path / "s.jsonl", [_prompt("push the branch"), _tool("Bash", command="ls")])
    (tmp_path / "s" / "subagents").mkdir(parents=True)
    _write(tmp_path / "s" / "subagents" / "a.jsonl", [_tool("Bash", command="make ci-local")])
    (tmp_path / "s" / "subagents" / "notes.txt").write_text("not a transcript\n", encoding="utf-8")
    return tmp_path / "s.jsonl"


def test_subagent_files_list_the_transcripts_and_refuse_a_directory_they_cannot_list(log: Path):
    directory = log.parent / "s" / "subagents"
    assert [p.name for p in subagent_files(log)] == ["a.jsonl"]
    with unlistable(directory), pytest.raises(SessionError, match=r"cannot read .*subagents: .*Permission denied") as err:
        subagent_files(log)
    assert str(err.value).startswith(f"cannot read {directory}: ")


def test_a_session_with_no_subagents_directory_has_no_subagents(log: Path):
    assert subagent_files(log.parent / "other.jsonl") == []
    assert subagent_files(log.parent / "s.txt") == []
    (log.parent / "s" / "subagents" / "a.jsonl").unlink()
    (log.parent / "s" / "subagents" / "notes.txt").unlink()
    (log.parent / "s" / "subagents").rmdir()
    assert subagent_files(log) == []


def test_the_session_tree_keeps_the_parent_and_records_the_directory_it_could_not_list(log: Path):
    assert [e.command for e in read_session_tree(log).events] == ["", "ls", "make ci-local"]
    with unlistable(log.parent / "s" / "subagents"):
        session = read_session_tree(log)
    assert [e.command for e in session.events] == ["", "ls"]
    assert len(session.errors) == 1 and session.errors[0].startswith(f"cannot read {log.parent / 's' / 'subagents'}: ")


def test_trace_reads_the_session_and_warns_about_a_subagents_directory_it_cannot_list(log: Path, capsys):
    with unlistable(log.parent / "s" / "subagents"):
        sessions, failed = _read_sessions([str(log)])
    assert failed is False and [e.command for e in sessions[0].events] == ["", "ls"]
    assert f"warning: {log}: cannot read {log.parent / 's' / 'subagents'}: " in capsys.readouterr().err
