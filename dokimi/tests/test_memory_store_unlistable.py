# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1506: a memory directory that cannot be listed is an error naming it, not a store with no topic files."""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.memory import MemoryStoreError, read_claude_memory
from tests.cli_refusal import refusal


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
def mem(tmp_path: Path) -> Path:
    (tmp_path / "MEMORY.md").write_text("# Index\n- [A](a.md) - hook\n", encoding="utf-8")
    (tmp_path / "a.md").write_text("---\nname: a\ndescription: about a\ntype: project\n---\n\nfact\n", encoding="utf-8")
    return tmp_path


def test_a_memory_directory_that_cannot_be_listed_is_refused_naming_it(mem: Path):
    assert [e.path for e in read_claude_memory(mem).entries] == ["a.md"]
    with unlistable(mem), pytest.raises(MemoryStoreError, match=r"cannot list the memory directory: .*Permission denied") as err:
        read_claude_memory(mem)
    assert str(err.value).startswith(f"{mem}: ")


def test_a_missing_or_non_directory_root_keeps_its_not_a_directory_error(mem: Path):
    for root in (mem / "missing", mem / "a.md"):
        with pytest.raises(MemoryStoreError, match="not a directory"):
            read_claude_memory(root)


def test_memory_lint_ends_in_an_input_error_for_a_directory_it_cannot_list(mem: Path):
    args = build_parser().parse_args(["memory", "lint", str(mem)])
    with unlistable(mem), refusal() as out:
        args.func(args)
    assert out.code == 2 and f"Error: {mem}: cannot list the memory directory: " in out.err
