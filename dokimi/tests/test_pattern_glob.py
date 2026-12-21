# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1384: a pattern the user gives (``trace consistency --arm``, session paths, ``--header``, ``--shared-lib``) expands
as ``glob.glob(pattern, recursive=True)`` does, and a directory it has to list but cannot is an error, not a smaller set."""

from __future__ import annotations

import glob
import itertools
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.novelty.symbols import _files
from dokimi.pattern_glob import expand, has_magic
from dokimi.files import InputError

needs_modes = pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0,
                                 reason="root lists a mode 111 directory")


@contextmanager
def _mode(path: Path, mode: int) -> Iterator[None]:
    path.chmod(mode)
    try:
        yield
    finally:
        path.chmod(0o755)


def _tree(root: Path) -> None:
    for name in ("docs/top.md", "docs/sub/a.md", "docs/sub/deep/b.md", "docs/.hid/c.md", "docs/.dot.md",
                 "x/docs/y.md", "inc[1]/h.h", "a/b/c.txt", "a/b2/c.txt", "top.txt", "top.md"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")


SEGMENTS = ("**", "*", "?", "d", "e", "a.md", "*.md", "d*", "[ad]", "f", ".h", "link", "")
MAX_SEGMENTS = 4


def _grid_patterns() -> list[str]:
    """Every pattern of one to four segments, none starting with an empty one or holding two empty ones in a row."""
    return ["/".join(segments) for count in range(1, MAX_SEGMENTS + 1)
            for segments in itertools.product(SEGMENTS, repeat=count)
            if segments[0] != "" and not any(a == b == "" for a, b in zip(segments, segments[1:], strict=False))]


@pytest.fixture(scope="module")
def grid_tree(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("grid")
    for name in ("a.md", "b.txt", "f", "d/a.md", "d/e/a.md", "d/e/f/x.md", ".h/a.md", "d/.h/a.md"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    (root / "empty").mkdir()
    os.symlink("d", root / "link")
    os.symlink("nowhere", root / "dangling")
    return root


def _differing(patterns: list[str], prefix: str) -> list[str]:
    return [p for p in (prefix + pattern for pattern in patterns)
            if expand(p) != sorted(set(glob.glob(p, recursive=True)))]


def _assert_none_differ(differing: list[str], total: int) -> None:
    shown = ", ".join(repr(p) for p in differing[:12])
    assert not differing, f"{len(differing)} of {total} patterns differ from glob.glob, the first: {shown}"


def test_a_listable_tree_gives_what_glob_gives_sorted_for_every_generated_pattern(grid_tree: Path, monkeypatch):
    """The 13 segments over one to four places: 28,248 patterns, each against ``glob.glob``, from the working
    directory (under a second on Linux; the absolute run below takes the same). The tree holds a hidden directory
    at two depths, an empty directory, a link to a directory and a link to nothing."""
    monkeypatch.chdir(grid_tree)
    patterns = _grid_patterns()
    assert len(patterns) == 28248
    _assert_none_differ(_differing(patterns, ""), len(patterns))


def test_an_absolute_pattern_gives_what_glob_gives_for_every_generated_pattern(grid_tree: Path):
    patterns = _grid_patterns()
    _assert_none_differ(_differing(patterns, f"{grid_tree}/"), len(patterns))


@pytest.mark.parametrize("pattern", ["./docs/*.md", "./**/*.md", "./*", "./docs/**", "./**", "./top.md", "././docs/*.md",
                                     "./docs/../top.md", "./docs/./top.md", "./nope/*"])
def test_a_leading_dot_slash_is_kept_in_what_glob_gives(tmp_path: Path, monkeypatch, pattern: str):
    _tree(tmp_path)
    monkeypatch.chdir(tmp_path)
    got = expand(pattern)
    assert got == sorted(set(glob.glob(pattern, recursive=True)))
    assert all(path.startswith(("./", ".\\")) for path in got)
    assert (got != []) == (pattern != "./nope/*")


@pytest.mark.parametrize("pattern", ["docs/.*", "docs/.*/*.md", "**/**/.*", "inc[[]1]/*.h", "docs//top.md"])
def test_a_dot_led_wildcard_an_escaped_bracket_and_a_double_slash_give_what_glob_gives(tmp_path: Path, monkeypatch,
                                                                                          pattern: str):
    """The grid has no segment of these: a wildcard after a leading dot, ``[[]`` and an empty middle segment."""
    _tree(tmp_path)
    monkeypatch.chdir(tmp_path)
    for p in (pattern, f"{tmp_path}/{pattern}"):
        got = expand(p)
        assert got == sorted(set(glob.glob(p, recursive=True)))
        assert got != []


def test_a_linked_directory_is_followed_as_glob_follows_it(tmp_path: Path):
    _tree(tmp_path)
    os.symlink(tmp_path / "docs" / "sub", tmp_path / "docs" / "link")
    assert str(tmp_path / "docs/link/a.md") in expand(f"{tmp_path}/docs/**/*.md")


def test_a_trailing_double_star_after_a_file_or_a_broken_link_matches_nothing(tmp_path: Path, monkeypatch):
    _tree(tmp_path)
    os.symlink(tmp_path / "nowhere", tmp_path / "broken")
    os.symlink(tmp_path / "docs", tmp_path / "link")
    monkeypatch.chdir(tmp_path)
    for pattern in ("top.txt/**", "docs/sub/a.md/**", "broken/**", "top.txt/**/", "docs/top.md/**/*.md"):
        assert glob.glob(pattern, recursive=True) == []
        assert expand(pattern) == []
    for pattern in ("link/**", "docs/**"):
        assert pattern.split("/")[0] + "/" in expand(pattern)


def test_a_leading_double_star_also_matches_the_working_directory_itself(tmp_path: Path, monkeypatch):
    _tree(tmp_path)
    monkeypatch.chdir(tmp_path)
    assert "top.md" in expand("**/*.md") and "docs/top.md" in expand("**/*.md")


@pytest.mark.parametrize("pattern", ["**/**", "**/**/**", "pkg/**/**", "**/**/*.py", "**/**/", "./**/**", "**/**/.*",
                                     "**/**/**/*.py", "**/x.py", "**/**/x.py"])
def test_a_run_of_double_stars_matches_no_empty_path(tmp_path: Path, monkeypatch, pattern: str):
    for name in ("pkg/a.py", "pkg/.h/b.py", ".hid/c.py", "empty/.keep", "x.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    (tmp_path / "empty" / ".keep").unlink()
    os.symlink(tmp_path / "pkg", tmp_path / "link")
    monkeypatch.chdir(tmp_path)
    got = expand(pattern)
    assert "" not in got
    if pattern == "**/**":
        assert got == ["empty", "empty/", "link", "link/", "link/a.py", "pkg", "pkg/", "pkg/a.py", "x.py"]


def test_a_link_that_loops_or_dangles_is_no_directory_and_lists_nothing(tmp_path: Path):
    _tree(tmp_path)
    os.symlink(tmp_path / "docs" / "loop", tmp_path / "docs" / "loop")
    os.symlink(tmp_path / "nowhere", tmp_path / "docs" / "dangling")
    for pattern in (f"{tmp_path}/docs/**/*.md", f"{tmp_path}/docs/*/a.md", f"{tmp_path}/docs/**"):
        assert expand(pattern) == sorted(set(glob.glob(pattern, recursive=True)))


@needs_modes
def test_a_link_into_a_directory_the_user_cannot_search_raises_not_skips(tmp_path: Path):
    (tmp_path / "runs").mkdir()
    (tmp_path / "runs" / "top.jsonl").write_text("x", encoding="utf-8")
    (tmp_path / "private" / "sub").mkdir(parents=True)
    (tmp_path / "private" / "sub" / "a.jsonl").write_text("x", encoding="utf-8")
    os.symlink(tmp_path / "private" / "sub", tmp_path / "runs" / "link")
    with _mode(tmp_path / "private", 0o000):
        assert glob.glob(f"{tmp_path}/runs/**/*.jsonl", recursive=True) == [str(tmp_path / "runs/top.jsonl")]
        with pytest.raises(PermissionError):  # walked below ``**``
            expand(f"{tmp_path}/runs/**/*.jsonl")
        with pytest.raises(PermissionError):  # a final ``**`` stats each name it walks
            expand(f"{tmp_path}/runs/**")
        with pytest.raises(PermissionError):  # listed by a directory-only ``*``
            expand(f"{tmp_path}/runs/*/a.jsonl")


def test_has_magic_is_glob_s_wildcard_set():
    assert [has_magic(t) for t in ("a/b.md", "a/*.md", "a?", "a[1]", "a/**")] == [False, True, True, True, True]


@needs_modes
def test_a_directory_the_double_star_must_list_but_cannot_raises_its_error(tmp_path: Path):
    _tree(tmp_path)
    pattern = f"{tmp_path}/docs/**/*.md"
    listable = expand(pattern)
    with _mode(tmp_path / "docs" / "sub", 0o111):
        assert glob.glob(pattern, recursive=True) != listable  # glob drops sub/a.md without a word
        with pytest.raises(PermissionError) as raised:
            expand(pattern)
    assert raised.value.filename == str(tmp_path / "docs" / "sub")
    assert expand(pattern) == listable


@needs_modes
def test_a_directory_a_magic_segment_must_list_but_cannot_raises(tmp_path: Path):
    _tree(tmp_path)
    with _mode(tmp_path / "docs", 0o111):
        with pytest.raises(PermissionError) as raised:
            expand(f"{tmp_path}/docs/*.md")
    assert raised.value.filename == str(tmp_path / "docs")


@needs_modes
def test_a_magic_segment_early_in_the_pattern_lists_only_the_directories_it_has_to(tmp_path: Path):
    _tree(tmp_path)
    (tmp_path / "other").mkdir()
    with _mode(tmp_path / "other", 0o111):  # passed through by a literal ``docs``: statted, not listed
        assert expand(f"{tmp_path}/*/docs/*.md") == [str(tmp_path / "x/docs/y.md")]


@needs_modes
def test_a_directory_only_a_literal_segment_passes_through_is_not_listed(tmp_path: Path):
    _tree(tmp_path)
    with _mode(tmp_path / "docs" / "sub", 0o111):
        assert expand(f"{tmp_path}/docs/sub/a.md") == [str(tmp_path / "docs/sub/a.md")]
        assert expand(f"{tmp_path}/docs/*/a.md") == [str(tmp_path / "docs/sub/a.md")]
        assert expand(f"{tmp_path}/docs/*.md") == [str(tmp_path / "docs/top.md")]
    with _mode(tmp_path / "docs", 0o311):
        assert expand(f"{tmp_path}/docs/sub/a.md") == [str(tmp_path / "docs/sub/a.md")]


@needs_modes
def test_a_hidden_directory_the_double_star_skips_is_not_listed(tmp_path: Path):
    _tree(tmp_path)
    with _mode(tmp_path / "docs" / ".hid", 0o111):
        assert expand(f"{tmp_path}/docs/**/*.md") == sorted(set(glob.glob(f"{tmp_path}/docs/**/*.md", recursive=True)))
        with pytest.raises(PermissionError):
            expand(f"{tmp_path}/docs/.*/*.md")


@needs_modes
def test_a_link_the_pattern_leaves_out_is_not_looked_at(tmp_path: Path):
    (tmp_path / "runs" / "open").mkdir(parents=True)
    (tmp_path / "runs" / "open" / "a.jsonl").write_text("x", encoding="utf-8")
    (tmp_path / "private" / "sub").mkdir(parents=True)
    os.symlink(tmp_path / "private" / "sub", tmp_path / "runs" / ".hidden")  # skipped by ``**``
    os.symlink(tmp_path / "private" / "sub", tmp_path / "runs" / "other")  # no match for ``open*``
    with _mode(tmp_path / "private", 0o000):
        assert expand(f"{tmp_path}/runs/open*/*.jsonl") == [str(tmp_path / "runs/open/a.jsonl")]
        (tmp_path / "runs" / "other").unlink()
        assert expand(f"{tmp_path}/runs/**/*.jsonl") == [str(tmp_path / "runs/open/a.jsonl")]
        os.symlink(tmp_path / "private" / "sub", tmp_path / "runs" / "other")
        with pytest.raises(PermissionError):  # the same link, matched by the pattern, is looked at
            expand(f"{tmp_path}/runs/o*/*.jsonl")


@needs_modes
def test_a_literal_segment_below_a_directory_the_user_cannot_search_raises(tmp_path: Path):
    for name in ("open", "private"):
        (tmp_path / "runs" / name / "sub").mkdir(parents=True)
        (tmp_path / "runs" / name / "sub" / "a.jsonl").write_text("x", encoding="utf-8")
    pattern = f"{tmp_path}/runs/*/sub/*.jsonl"
    with _mode(tmp_path / "runs" / "private", 0o000):
        with pytest.raises(PermissionError):
            expand(pattern)
    with _mode(tmp_path / "runs" / "private", 0o111):  # searchable: ``sub`` is statted, and listed
        assert expand(pattern) == sorted(set(glob.glob(pattern)))


def test_a_directory_that_is_not_there_lists_nothing(tmp_path: Path):
    assert expand(f"{tmp_path}/nope/**/*.md") == [] == expand(f"{tmp_path}/nope*/a")


def _arm_args(pattern: str):
    return build_parser().parse_args(["trace", "consistency", "--arm", f"base={pattern}"])


@needs_modes
def test_trace_arm_refuses_a_directory_it_cannot_list(tmp_path: Path, capsys):
    for name in ("top", "sub/a"):
        (tmp_path / "runs" / f"{name}.jsonl").parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "runs" / f"{name}.jsonl").write_text("{}\n", encoding="utf-8")
    from dokimi.commands.context import _trace_arms

    args = _arm_args(f"{tmp_path}/runs/**/*.jsonl")
    assert _trace_arms(args) == {"base": [str(tmp_path / "runs/sub/a.jsonl"), str(tmp_path / "runs/top.jsonl")]}
    with _mode(tmp_path / "runs" / "sub", 0o111):
        with pytest.raises(InputError) as raised:
            _trace_arms(args)
        with pytest.raises(InputError):
            args.func(args)
    message = str(raised.value)
    assert f"cannot list the directory {tmp_path / 'runs' / 'sub'}" in message and message.startswith("--arm ")
    capsys.readouterr()


def test_trace_arm_with_no_match_is_still_the_pattern_itself(tmp_path: Path):
    from dokimi.commands.context import _trace_arms

    pattern = f"{tmp_path}/none/*.jsonl"
    assert _trace_arms(_arm_args(pattern)) == {"base": [pattern]}


@needs_modes
def test_session_paths_refuse_a_directory_they_cannot_list(tmp_path: Path):
    from dokimi.commands.context import _session_paths

    (tmp_path / "logs" / "sub").mkdir(parents=True)
    (tmp_path / "logs" / "top.jsonl").write_text("{}\n", encoding="utf-8")
    (tmp_path / "logs" / "sub" / "a.jsonl").write_text("{}\n", encoding="utf-8")
    pattern = f"{tmp_path}/logs/**/*.jsonl"
    assert len(_session_paths([pattern])) == 2
    with _mode(tmp_path / "logs" / "sub", 0o111):
        with pytest.raises(InputError) as raised:
            _session_paths([pattern])
    assert f"cannot list the directory {tmp_path / 'logs' / 'sub'}" in str(raised.value)
    assert str(raised.value).startswith("session path ")


@needs_modes
def test_header_and_library_patterns_refuse_a_directory_they_cannot_list(tmp_path: Path):
    for name in ("docs/top.h", "docs/sub/a.h"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x", encoding="utf-8")
    pattern = f"{tmp_path}/docs/**/*.h"
    assert [p.name for p in _files([pattern], "header")] == ["a.h", "top.h"]
    for flag in ("header", "library"):
        with _mode(tmp_path / "docs" / "sub", 0o111):
            with pytest.raises(InputError) as raised:
                _files([pattern], flag)
        assert flag != "header" or str(raised.value).startswith("--header ")
        assert f"cannot list the directory {tmp_path / 'docs' / 'sub'}" in str(raised.value)
