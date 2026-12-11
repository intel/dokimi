# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""``probes._substitutions`` reads a deeply nested ``$(`` and ``$((`` without recursing, and the matcher gives up on a command
nested past 50 levels after one pass over its text (#1476)."""

from __future__ import annotations

import shlex
from collections.abc import Callable
from typing import Any

import pytest

from dokimi.repos import probes, shell_split


def _recursive_close_of(part: str, j: int) -> int:
    """The recursive ``_close_of`` as it was before it kept an explicit stack."""
    quote, depth = "", 0
    while j < len(part):
        c = part[j]
        if quote == "'":
            quote = "" if c == "'" else quote
        elif c == "\\":
            j += 1
        elif c == "'" and not quote:
            quote = "'"
        elif c == '"':
            quote = "" if quote == '"' else '"'
        elif part.startswith("$(", j):
            j = _recursive_close_of(part, j + 2)
        elif not quote and c == "(":
            depth += 1
        elif not quote and c == ")":
            if depth == 0:
                return j
            depth -= 1
        j += 1
    return len(part)


def _recursive_substitutions(part: str) -> tuple[list[str], str]:
    """The recursive ``_substitutions`` as it was, for a part with no ``case`` in it."""
    codes: list[str] = []
    rest: list[str] = []
    i = 0
    while i < len(part):
        if part.startswith("$((", i):
            end = _recursive_close_of(part, i + 3)
            codes.extend(_recursive_substitutions(part[i + 3:end])[0])
            i = end + 2
        elif part.startswith("$(", i):
            end = _recursive_close_of(part, i + 2)
            codes.append(part[i + 2:end])
            rest.append("_substitution_")
            i = end + 1
        elif part[i] == "`":
            j = part.find("`", i + 1)
            j = len(part) if j < 0 else j
            codes.append(part[i + 1:j])
            rest.append("_substitution_")
            i = j + 1
        else:
            rest.append(part[i])
            i += 1
    return codes, "".join(rest)


def _nestings(n: int) -> list[str]:
    """Inputs nested ``n`` deep: plain, double-quoted, arithmetic, with a quote or a paren around each level, unclosed."""
    return [
        "$(" * n + "x" + ")" * n,
        'echo "' + '$(echo "' * n + "x" + '")' * n + '"',
        "$((" * n + "1" + "))" * n,
        "".join(f"$(a{k} (" for k in range(n)) + "x" + ")".join(["", *[")"] * n]) + ")" * n,
        "$(a '" + "$(b ')' " * n,
        "echo " + '"$( ' * n,
        "$(a $(b" * n,
        "$(a $(b)" * n,
        "$(a `b $(" * n + "c" + ")" * n,
        "$(" * n + '"' + ")" * n + "'",
        "$(( $(a " * n + "))",
        '$(( "' * n + ")) $(b)",
        "$((" * n + "(" + "))" * n + ") `c`",
        "$(( ' $(a ' " * n + ")) b)" * n,
    ]


def test_close_of_returns_what_the_recursive_function_returned_at_depths_1_to_50() -> None:
    for n in range(1, 51):
        for text in _nestings(n):
            for j in (0, 2, 3):
                assert probes._close_of(text, j) == _recursive_close_of(text, j), (n, j, text)


def test_substitutions_return_what_the_recursive_function_returned_at_depths_1_to_50() -> None:
    for n in range(1, 51):
        for text in _nestings(n):
            assert probes._substitutions(text) == _recursive_substitutions(text), (n, text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("$(a $(b", 7),
        ("$(a $(b)", 8),
        ("$(a $(b))", 8),
        ('$(a "$(b)" )', 11),
        ('$(a "$(b)")x', 10),
        ("$(a ')' $(b))", 12),
    ],
)
def test_a_nested_substitution_is_skipped_whole_and_an_unclosed_one_leaves_the_outer_unclosed(text: str, expected: int) -> None:
    assert probes._close_of(text, 2) == expected
    assert _recursive_close_of(text, 2) == expected


def test_the_outer_quote_and_depth_survive_a_nested_substitution() -> None:
    assert probes._close_of('"a $(b) )" )', 0) == 11
    assert probes._close_of("(a $(b) ) )", 0) == 10
    assert probes._close_of('"a $(b ")" ) )', 0) == len('"a $(b ")" ) )')


def test_codes_of_a_nested_arithmetic_substitution_come_first_depth_first() -> None:
    text = "$(( $(a) + $(( $(b) )) + $(c) )) $(d) $((e)) `f`"
    assert probes._substitutions(text) == (["a", "b", "c", "d", "f"], " _substitution_  _substitution_")
    assert probes._substitutions(text) == _recursive_substitutions(text)


@pytest.mark.parametrize("n", [2000, 5000])
@pytest.mark.parametrize("opener", ['"$( ', "$( "])
def test_a_deeply_nested_unclosed_substitution_is_one_code_to_the_end_of_the_part(opener: str, n: int) -> None:
    text = "echo " + opener * n
    codes, rest = probes._substitutions(text)
    assert codes == [text[text.index("$(") + 2:]]
    assert rest == "echo " + ('"' if opener[0] == '"' else "") + "_substitution_"


@pytest.mark.parametrize("n", [1200, 2000])
def test_a_deeply_nested_unclosed_arithmetic_substitution_has_no_code_and_leaves_the_echo(n: int) -> None:
    assert probes._substitutions("echo " + "$((" * n) == ([], "echo ")


def test_a_deep_arithmetic_substitution_keeps_the_code_in_its_innermost_body() -> None:
    n = 1500
    assert probes._substitutions("$((" * n + "$(x)" + "))" * n) == (["x"], "")
    assert probes._substitutions("$((" * 5 + "$(x)" + "))" * 5) == _recursive_substitutions("$((" * 5 + "$(x)" + "))" * 5)


def test_an_arithmetic_substitution_is_paired_with_its_closer_in_one_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    counts = []
    for n in (500, 1000):
        calls = {"_close_of": 0}
        monkeypatch.setattr(probes, "_close_of", _counting(shell_split.close_of, calls, "_close_of"))
        probes._substitutions("$((" * n)
        counts.append(calls["_close_of"])
    assert counts == [1, 1]  # one scan pairs every level, from the first ``$((``


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("echo x", 0),
        ("echo $(a) $(b)", 1),
        ("echo $(a $(b) $(c))", 2),
        ("$(($((1))))", 2),
        ("echo $(( (1) + $(a) ))", 2),
        ("echo '$($($(' $(a)", 1),
        ('echo "$(a "$(b)")"', 2),
        ("echo $(a ')' $(b))", 2),
        ("echo $(a) ) $(b $(c", 2),
        ("echo $(a $(b $(c", 3),
        ("echo \\$(a)", 0),
    ],
)
def test_max_nesting_counts_the_substitutions_open_at_once(text: str, expected: int) -> None:
    assert shell_split.max_nesting(probes._mask(text)) == expected


@pytest.mark.parametrize(
    "command",
    [
        "echo " + "$(" * 51 + "x" + ")" * 51,
        "echo " + '"$( ' * 2000,
        "echo " + "$((" * 1500,
        "pwsh -Command " * 51 + "nproc",
        "bash -c '" + "$(" * 50 + "x" + ")" * 50 + "'",
    ],
)
def test_the_matcher_gives_up_past_50_levels(command: str) -> None:
    with pytest.raises(RecursionError, match="deeper than the matcher reads"):
        list(probes._pipelines(command))


def test_the_matcher_still_reads_a_command_nested_50_levels() -> None:
    assert len(list(probes._pipelines("echo " + "$(" * 50 + "x" + ")" * 50))) == 51
    assert list(probes._pipelines("pwsh -Command " * 50 + "nproc"))[-1] == [["nproc"]]
    assert list(probes._pipelines("bash -c '" + "$(" * 49 + "x" + ")" * 49 + "'"))[:2] == [
        [["bash", "-c", "$(" * 49 + "x" + ")" * 49]], [["x"]],
    ]


def _counting(real: Callable[..., Any], calls: dict[str, int], name: str) -> Callable[..., Any]:
    def counted(*args: Any) -> Any:
        calls[name] += 1
        return real(*args)
    return counted


@pytest.mark.parametrize("shell", [False, True])
def test_the_give_up_reads_the_substitutions_in_one_scan_whatever_the_depth(monkeypatch: pytest.MonkeyPatch, shell: bool) -> None:
    calls: dict[str, int] = {"_mask": 0, "_close_of": 0}
    for name in calls:
        monkeypatch.setattr(probes, name, _counting(getattr(probes, name), calls, name))
    seen = []
    for n in (1500, 3000):
        nest = "$(" * n + "x" + ")" * n
        with pytest.raises(RecursionError, match="deeper than the matcher reads"):
            list(probes._pipelines(f"bash -c '{nest}'" if shell else f"echo {nest}"))
        seen.append(dict(calls))
        calls.update({"_mask": 0, "_close_of": 0})
    assert seen == [{"_mask": 4 if shell else 2, "_close_of": 1}] * 2  # the ``flat`` scan pairs every level in one ``_close_of``; the same counts at 1500 and 3000 levels


class _Counted(str):
    """A string that adds the length of each text it translates to ``translated``."""

    translated = 0

    def __getitem__(self, key: Any) -> Any:
        item = super().__getitem__(key)
        return _Counted(item) if isinstance(key, slice) else item

    def translate(self, table: Any) -> str:
        _Counted.translated += len(self)
        return super().translate(table)


@pytest.mark.parametrize("n", [500, 1000])
def test_sibling_arithmetic_substitutions_prepare_the_padded_text_of_their_part_once(n: int) -> None:
    command = "echo case " + "$((1)) " * n
    _Counted.translated = 0
    codes, rest = probes._substitutions(_Counted(command))
    assert (codes, rest) == ([], command.replace("$((1))", ""))
    assert _Counted.translated == len(command)


@pytest.mark.parametrize("n", [500, 1000])
def test_a_deep_arithmetic_nest_holding_case_prepares_the_padded_text_once(n: int) -> None:
    command = "echo " + "$((" * n + "$(nproc) case" + "))" * n
    _Counted.translated = 0
    codes, rest = probes._substitutions(_Counted(command))
    assert (codes, rest) == (["nproc"], "echo ")
    assert _Counted.translated == len(command)  # not once per ``$((`` frame, which made a deep nest quadratic


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("nproc # " + "$(" * 51, [[["nproc"]]]),
        ("nproc # " + "$(" * 3000 + "\nnproc", [[["nproc"]], [["nproc"]]]),
        ("nproc;# " + "$(" * 51, [[["nproc"]]]),
    ],
)
def test_a_substitution_in_a_comment_does_not_count_toward_the_give_up(command: str, expected: list[list[list[str]]]) -> None:
    assert list(probes._pipelines(command)) == expected


@pytest.mark.parametrize("command", ['echo "# " ' + "$(" * 51, "echo a#" + "$(" * 51, "echo '#' " + "$(" * 51 + "x" + ")" * 51])
def test_a_hash_that_starts_no_comment_leaves_the_substitutions_after_it_counted(command: str) -> None:
    with pytest.raises(RecursionError, match="deeper than the matcher reads"):
        list(probes._pipelines(command))


def test_a_substitution_and_the_shell_script_inside_it_count_their_levels_together(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(probes, "_MAX_NESTING", 2)
    assert len(list(probes._pipelines("echo $(echo $(x))"))) == 3
    with pytest.raises(RecursionError, match="deeper than the matcher reads"):
        list(probes._pipelines("echo $(bash -c 'echo $(x)')"))


def test_a_backtick_substitution_ends_at_its_closing_backtick() -> None:
    assert probes._substitutions("`a`b `c`d") == (["a", "c"], "_substitution_b _substitution_d")


def test_max_nesting_reads_on_right_after_a_stray_closer() -> None:
    assert shell_split.max_nesting("x)$(a $(b))") == 2


def test_close_of_skips_an_escaped_closer_and_a_single_quote_inside_double_quotes() -> None:
    assert shell_split.close_of("a \\) b)", 0) == 6
    assert shell_split.close_of('"it\'s" )', 0) == 7


def test_close_of_records_where_each_nested_substitution_closes() -> None:
    found: dict[int, int] = {}
    assert shell_split.close_of("$(a $(b))", 2, found) == 8
    assert found == {6: 7, 2: 8}


def test_a_substitution_inside_arithmetic_is_paired_by_the_scan_of_the_arithmetic(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"_close_of": 0}
    monkeypatch.setattr(probes, "_close_of", _counting(shell_split.close_of, calls, "_close_of"))
    assert probes._substitutions("$((" * 3 + "$(x)" + "))" * 3) == (["x"], "")
    assert calls["_close_of"] == 1


def test_the_matcher_reads_a_command_nested_ten_deep_as_it_always_did() -> None:
    assert list(probes._pipelines("echo " + "$(" * 3 + "x" + ")" * 3)) == [
        [["x"]], [["_substitution_"]], [["_substitution_"]], [["echo", "_substitution_"]],
    ]
    pipelines = list(probes._pipelines("echo " + "$(" * 10 + "x" + ")" * 10))
    assert pipelines == [[["x"]]] + [[["_substitution_"]]] * 9 + [[["echo", "_substitution_"]]]


def _nested_shells(n: int) -> str:
    script = "echo x"
    for _ in range(n):
        script = "bash -c " + shlex.quote(script)
    return script


def test_the_matcher_counts_the_levels_of_nested_shell_scripts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(probes, "_MAX_NESTING", 3)
    assert list(probes._pipelines(_nested_shells(3)))[-1] == [["echo", "x"]]
    with pytest.raises(RecursionError, match="deeper than the matcher reads"):
        list(probes._pipelines(_nested_shells(4)))
    with pytest.raises(RecursionError, match="deeper than the matcher reads"):
        list(probes._pipelines(_nested_shells(6)))


@pytest.mark.parametrize("n", [3, 3000])
def test_a_deeply_nested_closed_substitution_is_one_code_holding_the_rest(n: int) -> None:
    text = "$(" * n + "x" + ")" * n
    codes, rest = probes._substitutions(text)
    assert codes == ["$(" * (n - 1) + "x" + ")" * (n - 1)]
    assert rest == "_substitution_"
    assert probes._close_of(text, 2) == len(text) - 1
