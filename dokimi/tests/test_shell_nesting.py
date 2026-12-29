# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``context.shell`` reads a substitution and a quote nested many levels deep (#2306), in time linear in the line (#2305)."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from dokimi.context import shell, shell_cases, shell_directory
from dokimi.external import command_checks, command_shell
from dokimi.repos import shell_functions, shell_redirects, shell_split, shell_walk

CASE_SHAPES = {"case": "$( case ", "case in": "$( case x in "}
DEPTH = 5000

#: opener and closer of one level, and the one word `tokens` gives for the whole nest: left open, and closed
NESTS = {
    "quoted": ('"$( ', ')"', "$( SUBST", "$( SUBST)"),
    "backtick and quoted": ('`"$( ', ')"`', "SUBST$( `SUBST", "SUBST$( `SUBST`)SUBST"),
    "quoted parameter": ('"${x:-$( ', ')}"', "${x:-$( ${x:-SUBST", "${x:-$( ${x:-SUBST})}"),
    "quote in a substitution": ('$( "', '")', "SUBST", "SUBST"),
    "command in a quote": ('$(echo "', '")', "SUBST", "SUBST"),
    "quoted with a case": ('"$( case x in x) ', ';; esac)"', "$( case x in x) SUBST", "$( case x in x) SUBST;; esac)"),
    "quoted with a backtick": ('"$( `a` ', ')"', "$( `a` SUBST", "$( `a` SUBST)"),
}


@pytest.mark.parametrize("nest", NESTS.values(), ids=NESTS)
@pytest.mark.parametrize("closed", [False, True], ids=["open", "closed"])
def test_a_deeply_nested_substitution_is_read_as_one_word(nest: tuple[str, str, str, str], closed: bool) -> None:
    opener, closer, open_word, closed_word = nest
    head = "echo > out.txt " + opener * DEPTH + ("x" + closer * DEPTH if closed else "")
    line = head + " && true"
    words = ["echo", ">", "out.txt", closed_word, "&&", "true"] if closed else ["echo", ">", "out.txt", open_word]
    assert shell.tokens(line) == words
    assert shell.parens(line) == (0, 0)
    assert shell.split_commands(line) == ([(head, "&&"), ("true", "")] if closed else [(line, "")])  # open: `&&` is inside it
    assert shell.write_targets(line) == [("out.txt", False)]


@pytest.mark.parametrize("line", [
    'echo $( "$()" )',  # an empty substitution in a quote
    "echo $( '$(' )",  # a `$(` in single quotes opens nothing
    'echo $( ${a:-$(")")} )',  # in `${...}`, a substitution is read from its first character
])
def test_a_nested_substitution_ends_at_its_own_closer(line: str) -> None:
    assert shell.split_commands(line + " && true") == [(line, "&&"), ("true", "")]


@pytest.mark.parametrize("line", [
    "echo $( (a) case b)",  # a `case` after a subshell is no command word
    "echo $( case x in y) (echo case in);; esac)",  # nor is one that is an argument inside a subshell of an arm
    "echo $( case w in a) case x in (x) esac ;; esac)",  # an `esac` right after a `(x)` pattern closes its own block
])
def test_a_case_block_leaves_the_substitution_its_own_closer(line: str) -> None:
    assert shell.split_commands(line + " && true") == [(line, "&&"), ("true", "")]


def test_a_shell_guard_retains_its_outer_text_and_the_following_read() -> None:
    guard = "[[ a == b || c == d ]]"
    command = f"{guard} && cat README"
    assert shell_split.split_script(command) == [
        shell_split.Part(guard, "&&", False, guard),
        shell_split.Part("cat README", "", False, "cat README"),
    ]
    assert shell_walk.shell_reads(command, "/w") == ["/w/README"]


def test_an_unmatched_test_opener_leaves_the_following_command() -> None:
    script = "[[ 1  2]\n [ 3  4]]\npip install scipy"
    command = "pip install scipy"
    assert shell_split.split_script(script)[-1] == shell_split.Part(command, "", False, command)


def test_case_as_a_test_operand_does_not_open_a_case_block() -> None:
    substitution = 'echo $([[ (case == case) ]])'
    assert shell_split.substitution_end(substitution + '; pytest', 7) == len(substitution)


def test_arithmetic_inside_a_quoted_substitution_keeps_its_closer() -> None:
    substitution = 'echo "$( ((case + 1)); echo ok)"'
    assert shell_split.substitution_end(substitution, 8) == len(substitution) - 1


def test_only_the_depth_of_an_open_substitution_is_inside_one() -> None:
    cases = shell_cases.Cases()
    cases.subs = [2, 4]
    assert [d for d in range(1, 6) if cases.in_substitution(d)] == [2, 4]


class _CountingDepths(list[int]):
    """The open ``$(`` depths, counting each entry a lookup or a scan reads."""

    read = 0

    def __getitem__(self, key: Any) -> Any:
        _CountingDepths.read += 1
        return super().__getitem__(key)

    def __iter__(self) -> Iterator[int]:
        for depth in super().__iter__():
            _CountingDepths.read += 1
            yield depth

    def __contains__(self, depth: object) -> bool:
        return any(item == depth for item in self)


@pytest.mark.parametrize("shape", CASE_SHAPES.values(), ids=CASE_SHAPES)
def test_a_case_word_does_not_read_every_open_substitution(shape: str, monkeypatch: pytest.MonkeyPatch) -> None:
    init = shell_cases.Cases.__init__

    def counting(self: shell_cases.Cases) -> None:
        init(self)
        self.subs = _CountingDepths()

    monkeypatch.setattr(shell_cases.Cases, "__init__", counting)
    for n in (500, 1000, 2000):
        monkeypatch.setattr(_CountingDepths, "read", 0)
        line = "echo " + shape * n
        shell.parens(line)
        assert 0 < _CountingDepths.read <= 5 * len(line), n


@pytest.mark.parametrize("shape", [*CASE_SHAPES.values(), '"$( '], ids=[*CASE_SHAPES, "quoted"])
def test_the_walk_takes_each_character_a_constant_number_of_times(shape: str, monkeypatch: pytest.MonkeyPatch) -> None:
    steps = [0]
    start = shell_cases.Cases.start

    def counting(self: shell_cases.Cases, text: str, j: int) -> None:
        steps[0] += 1
        start(self, text, j)

    monkeypatch.setattr(shell_cases.Cases, "start", counting)
    for n in (500, 1000, 2000):
        line = "echo " + shape * n
        for read in (shell.parens, shell.tokens, shell.split_commands, shell.write_targets):
            steps[0] = 0
            read(line)
            assert steps[0] <= 3 * len(line), (read.__name__, n)
            assert steps[0] or read is shell.split_commands, (read.__name__, n)  # it reads a quoted `$(` with no walk


def _printed(line: str) -> object:
    scan = command_shell.ShellScan()
    return list(command_shell.directory_changes(command_shell.without_printed(line, scan), scan))


#: each public reader of a shell line
READERS: dict[str, Callable[[str], object]] = {
    **{name: getattr(shell, name) for name in (
        "split_commands", "segments", "tokens", "parens", "clean", "program", "step_text", "written", "write_mode",
        "write_targets", "written_files")},
    "background_starts": lambda line: shell.background_starts([(line, "&")]),
    "write_directories": lambda line: shell_directory.write_directories([(line, "")], "/w"),
    "split_script": shell_split.split_script,
    "substitution_end": lambda line: shell_split.substitution_end(line, 0),
    "close_of": lambda line: shell_split.close_of(line, 0),
    "max_nesting": shell_split.max_nesting,
    "shell_walked": shell_walk.shell_walked,
    "standalone_command": shell_walk.standalone_command,
    "unwrap_shell": shell_walk.unwrap_shell,
    **{name: getattr(shell_redirects, name) for name in ("bare", "masked", "may_fail_redirect", "without_redirects", "without_stderr")},
    "define": lambda line: shell_functions.define({}, line),
    "without_printed": _printed,
    "skill_md_findings": lambda line: command_checks.skill_md_findings(f"```bash\n{line}\n```\n"),
}
STILL_RECURSES: frozenset[str] = frozenset()  # readers that raise on a deep nest; this set only shrinks


@pytest.mark.parametrize("name", READERS)
def test_no_public_shell_reader_recurses_once_a_nesting_level(name: str) -> None:
    failed = False
    for opener, closer, _, _ in list(NESTS.values())[:5]:
        for line in ("echo " + opener * DEPTH, "echo " + opener * DEPTH + "x" + closer * DEPTH):
            try:
                READERS[name](line)
            except RecursionError:
                failed = True
    assert failed == (name in STILL_RECURSES)


def test_every_public_reader_of_context_shell_is_in_the_class_check() -> None:
    public = {
        name for name, value in vars(shell).items()
        if inspect.isfunction(value) and value.__module__ == shell.__name__ and not name.startswith("_")
    }
    assert public - set(READERS) == {"writes_file"}  # takes a program name, not a line
