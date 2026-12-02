# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A ``$(`` ends at its own ``)``, not at the ``)`` of a ``case`` pattern inside it (#1380)."""

from __future__ import annotations

import pytest

from dokimi.repos import probes
from dokimi.repos.environment import risks
from dokimi.repos.l0 import core
from dokimi.repos.shell_split import Part, split_script, substitution_end

CASE_BODY = "case x in x) rm -rf /;; esac"


def test_a_case_pattern_paren_does_not_end_a_double_quoted_substitution() -> None:
    text = f'echo "$({CASE_BODY})" ls'
    assert risks._double_quoted_substitutions(text) == [CASE_BODY]
    assert ["rm", "-rf", "/"] in risks._segments(text)


@pytest.mark.parametrize(
    ("text", "bodies"),
    [
        ('echo "$(echo $(echo a))" ls', ["echo $(echo a)"]),
        ('echo "$(a; (b))" ls', ["a; (b)"]),
        ('echo "$(unclosed" ls', []),
        ('echo "`rm x`" ls', ["rm x"]),
        ('echo "$(rm x)', ["rm x"]),
    ],
)
def test_other_double_quoted_substitutions_are_read_as_before(text: str, bodies: list[str]) -> None:
    assert risks._double_quoted_substitutions(text) == bodies


def test_a_case_pattern_paren_does_not_end_a_substitution_in_a_command_line() -> None:
    assert core._substitutions("echo $(case x in x) echo a;; esac) && rm y") == "echo $_ && rm y"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("echo $(echo $(echo a)) && rm y", "echo $_ && rm y"),
        ("echo $((1+2)) && rm y", "echo $_ && rm y"),
        ("echo $(a; (b)) && rm y", "echo $_ && rm y"),
        ("echo ${a:-b} && rm y", "echo $_ && rm y"),
        ("echo $HOME && rm y", "echo $HOME && rm y"),
        ("echo ${a:-${b}} && rm y", "echo $_ && rm y"),
        ("echo ${a:-b && rm y", "echo ${a:-b && rm y"),
        ("echo `a b` && rm y", "echo $_ && rm y"),
        ("echo `a && rm y", "echo `a && rm y"),
        ("echo $(unclosed && rm y", "echo $(unclosed && rm y"),
        ("echo $(a (b) && rm y", "echo $(a (b) && rm y"),
    ],
)
def test_other_substitutions_in_a_command_line_are_read_as_before(text: str, expected: str) -> None:
    assert core._substitutions(text) == expected


def test_a_quoted_paren_does_not_end_a_substitution() -> None:
    assert risks._double_quoted_substitutions('echo "$(echo ")")" ls') == ['echo ")"']
    assert core._substitutions('echo $(echo ")") && rm y') == "echo $_ && rm y"


def test_a_case_pattern_paren_does_not_end_a_substitution_in_a_probe_part() -> None:
    codes, rest = probes._substitutions("echo $(case x in x) echo a;; esac) && rm y")
    assert codes == ["case x in x) echo a;; esac"]
    assert rest == "echo _substitution_ && rm y"
    assert probes._substitutions("echo $(case x in x) echo a") == (["case x in x) echo a"], "echo _substitution_")


def test_a_quoted_substitution_inside_a_double_quoted_one_has_its_own_quotes() -> None:
    text = 'echo "$(echo "$(echo ")(")"; rm -rf /)"'
    assert ["rm", "-rf", "/"] in risks._segments(text)
    assert risks._double_quoted_substitutions(text) == ['echo "$(echo ")(")"; rm -rf /']
    assert core._substitutions('echo $(echo "$(echo ")(")"; ls) && rm y') == "echo $_ && rm y"
    assert substitution_end('echo "$(echo ")")" x) y', 0) == len('echo "$(echo ")")" x)')


@pytest.mark.parametrize(
    "text",
    ['a "$(")")" b)', 'a "$(f (g) h)" i)', "a '$(' b)", 'a "$(b) $(c)" d)'],
)
def test_a_substitution_in_double_quotes_closes_at_its_own_paren(text: str) -> None:
    assert substitution_end(text + " c", 0) == len(text)


def test_split_script_keeps_a_double_quoted_substitution_in_its_string() -> None:
    assert split_script('echo "$(a; b)"; c') == [
        Part('echo "$(a; b)"', ";", False, 'echo "$(a; b)"'),
        Part("c", "", False, "c"),
    ]


def test_a_double_quoted_case_substitution_ends_at_its_own_paren_in_a_pipeline() -> None:
    assert ["nproc"] in probes.command_stages('echo "$(case x in x) echo a;; esac)" | nproc')


def test_an_arithmetic_expansion_with_a_variable_named_case_ends_at_its_own_parens() -> None:
    assert risks._double_quoted_substitutions('"$((case + 1))" "$(rm -rf /)"') == ["(case + 1)", "rm -rf /"]
    assert risks._double_quoted_substitutions('"$(echo $(( (case + 1) )))" "$(rm -rf /)"')[-1] == "rm -rf /"
    assert core._substitutions('echo $((case + 1)) $(rm y) && ls') == "echo $_ $_ && ls"
    assert substitution_end("$(echo $((case + 1)) $(rm y)) x", 2) == len("$(echo $((case + 1)) $(rm y))")
    assert probes._substitutions('echo "$(echo $((case + 1)))" "$(rm y)"')[0] == ["echo $((case + 1))", "rm y"]


def test_split_script_reads_an_arithmetic_expansion_named_case_and_a_case_substitution_whole() -> None:
    assert [p.text for p in split_script("echo $((case + 1)) && c; d")] == ["echo $((case + 1))", "c", "d"]
    assert [p.text for p in split_script("echo $(case x in a) b; c;; esac) && e")] == [
        "echo $(case x in a) b; c;; esac)",
        "e",
    ]
    assert [(p.text, p.in_subshell) for p in split_script("case x in a) b;; esac; c")] == [
        ("case x in a) b", True),  # holds a parenthesis
        ("esac", False),
        ("c", False),
    ]


def test_a_case_after_an_arithmetic_expansion_in_a_substitution_is_still_a_case() -> None:
    assert risks._double_quoted_substitutions('"$(echo $((1)); case x in x) echo a;; esac)" "$(rm y)"') == [
        "echo $((1)); case x in x) echo a;; esac",
        "rm y",
    ]


def test_a_nested_and_an_unclosed_substitution_in_a_probe_part_are_read_as_before() -> None:
    assert probes._substitutions("echo $(echo $(echo a)) && rm y") == (["echo $(echo a)"], "echo _substitution_ && rm y")
    assert probes._substitutions("echo $(unclosed && rm y") == (["unclosed && rm y"], "echo _substitution_")


def test_an_empty_case_closes_at_the_esac_after_its_in_and_the_substitution_at_the_next_paren() -> None:
    assert [p.text for p in split_script("echo $(case x in esac) && rm y")] == ["echo $(case x in esac)", "rm y"]
    assert [p.text for p in split_script("echo $(case x in a) b;; esac; case y in esac) && rm y")] == [
        "echo $(case x in a) b;; esac; case y in esac)",
        "rm y",
    ]
    assert [p.text for p in split_script("echo $(case x esac) && rm y")] == ["echo $(case x esac) && rm y"]
    assert substitution_end("$(case x in esac) rest", 2) == len("$(case x in esac)")
    assert [p.text for p in split_script("echo $(case x in a) echo in esac) && rm y")] == ["echo $(case x in a) echo in esac) && rm y"]


def test_an_inner_case_in_a_nested_substitution_does_not_hide_the_outer_empty_case_end() -> None:
    text = 'echo "$(case "$(case x in x) echo x;; esac)" in esac)" "$(rm -rf /)"'
    assert risks._double_quoted_substitutions(text) == ['case "$(case x in x) echo x;; esac)" in esac', "rm -rf /"]
    assert substitution_end(text, 8) == text.index('" "$(rm')
    assert core._substitutions('echo $(case "$(case x in x) echo x;; esac)" in esac) && rm y') == "echo $_ && rm y"
    assert probes._substitutions('echo "$(case "$(case x in x) echo x;; esac)" in esac)" "$(rm y)"')[0][-1] == "rm y"


def test_the_word_case_after_a_command_in_a_substitution_opens_no_case() -> None:
    assert [p.text for p in split_script("echo $(echo case x) && rm y")] == ["echo $(echo case x)", "rm y"]


def test_an_esac_or_case_that_closes_or_opens_nothing_leaves_the_substitution_to_its_own_paren() -> None:
    for text in (
        "echo $(esac) && rm y",
        "echo $(echo esac) && rm y",
        "echo $(true; (echo a) case x) && rm y",
        "echo $(if x; then case y in z) echo;; esac; fi) && rm y",
        "echo $(case x in a) echo $(echo b) case y;; esac) && rm y",
    ):
        assert [p.text for p in split_script(text)] == [text.removesuffix(" && rm y"), "rm y"]


def test_an_arithmetic_command_with_a_variable_named_case_opens_no_case() -> None:
    text = 'echo "$( ((case + 1)); echo ok)" "$(rm -rf /)"'
    assert risks._double_quoted_substitutions(text) == [" ((case + 1)); echo ok", "rm -rf /"]
    assert core._substitutions("echo $( ((case + 1)); echo ok) $(rm y) && ls") == "echo $_ $_ && ls"
    assert substitution_end("$( ((case + 1)); echo ok) x", 2) == len("$( ((case + 1)); echo ok)")
    assert probes._substitutions('echo "$( ((case + 1)); echo ok)" "$(rm y)"')[0] == [" ((case + 1)); echo ok", "rm y"]


def test_an_escaped_or_single_quoted_semicolon_before_case_opens_no_case_in_a_probe_part() -> None:
    assert ["nproc"] in probes.command_stages(r"echo $(echo \;case x in x) | nproc")
    assert ["nproc"] in probes.command_stages("echo $(echo ';case x in x') | nproc")
    codes, rest = probes._substitutions(probes._mask(r"echo $(echo \;case x in x) && rm y"))
    assert len(codes) == 1 and "rm y" not in codes[0]
    assert rest == "echo _substitution_ && rm y"


def test_a_semicolon_in_double_quotes_still_opens_the_case_after_it_in_a_probe_part() -> None:
    assert probes._substitutions('echo "$(echo a;case x in x) echo b;; esac)" && rm y') == (
        ["echo a;case x in x) echo b;; esac"],
        'echo "_substitution_" && rm y',
    )


def test_a_masked_semicolon_in_each_kind_of_quote_is_restored() -> None:
    text = r"""echo "a;b&c|d" 'e;f' g\;h"""
    assert probes._restore(probes._mask(text)) == text.replace("\\;", ";")


def test_an_empty_substitution_ends_at_its_own_paren_in_a_probe_part() -> None:
    assert probes._substitutions("echo $() && rm y") == ([""], "echo _substitution_ && rm y")
