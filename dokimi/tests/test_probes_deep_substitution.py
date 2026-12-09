# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""``probes._substitutions`` reads a deeply nested ``$(`` and ``$((`` without recursing (#1476)."""

from __future__ import annotations

import shlex

import pytest

from dokimi.repos import probes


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


@pytest.mark.parametrize("extra", [1, 5])
def test_the_matcher_gives_up_at_once_on_a_command_nested_past_the_limit(extra: int) -> None:
    n = probes._MAX_NESTING + extra
    with pytest.raises(RecursionError, match="deeper than the matcher reads"):
        list(probes._pipelines("echo " + "$(" * n + "x" + ")" * n))


def test_the_matcher_still_reads_a_command_nested_up_to_the_limit() -> None:
    n = probes._MAX_NESTING
    assert len(list(probes._pipelines("echo " + "$(" * n + "x" + ")" * n))) == n + 1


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
