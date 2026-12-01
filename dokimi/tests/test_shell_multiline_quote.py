# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A double-quoted string that runs over lines inside ``$(...)`` is one string (#1395)."""

from __future__ import annotations

import pytest

from dokimi.context.prefilter import _without_heredoc_bodies
from dokimi.context.shell import split_commands

HEREDOC = " <<EOF\ncat DECOY.md\nEOF\ncat AGENTS.md\n"


def test_a_string_over_lines_inside_a_substitution_in_a_string_is_one_command():  # #1395
    assert split_commands('echo "$(echo "a\nb")"' + HEREDOC) == [
        ('echo "$(echo "a\nb")" <<EOF', "\n"), ("cat AGENTS.md", "\n")]


def test_a_plain_string_over_lines_stays_one_command():  # #1395: the sibling case
    assert split_commands('echo "a\nb"' + HEREDOC) == [('echo "a\nb" <<EOF', "\n"), ("cat AGENTS.md", "\n")]


@pytest.mark.parametrize("command, parts", [
    ("echo \"$(echo 'a\nb')\" && x", [("echo \"$(echo 'a\nb')\"", "&&"), ("x", "")]),
    ('echo "$(echo "a\nb$(echo "c\nd")")" && x', [('echo "$(echo "a\nb$(echo "c\nd")")"', "&&"), ("x", "")]),
    ('echo "$(echo "a)\nb")" && x', [('echo "$(echo "a)\nb")"', "&&"), ("x", "")]),
    ('echo "$(echo x) y\nz" ; w', [('echo "$(echo x) y\nz"', ";"), ("w", "")]),
    ('echo "$((1 + 2))\nz" ; w', [('echo "$((1 + 2))\nz"', ";"), ("w", "")]),
    ('cat <<<"$(echo "a\nb")" && x', [('cat <<<"$(echo "a\nb")"', "&&"), ("x", "")]),
], ids=["single-quoted", "nested-substitution", "paren-in-string", "string-resumes", "arithmetic", "here-string"])
def test_the_quotes_inside_a_substitution_in_a_string_are_read_across_lines(command, parts):  # #1395
    assert split_commands(command) == parts


@pytest.mark.parametrize("command, first", [
    ('echo "$(echo \\\n# (\nx)" && cat AGENTS.md', 'echo "$(echo \\\n# (\nx)"'),
    ('echo "$(printf %s ${v:-(})" && cat AGENTS.md', 'echo "$(printf %s ${v:-(})"'),
    ('echo "$(printf %s ${v:-${w:-(}})" && cat AGENTS.md', 'echo "$(printf %s ${v:-${w:-(}})"'),
    ('echo "$(printf %s ${v:-"}("})" && cat AGENTS.md', 'echo "$(printf %s ${v:-"}("})"'),
    ('echo "$(echo [[)" && cat AGENTS.md', 'echo "$(echo [[)"'),
    ('echo "$(printf %s ${v:-\\}(})" && cat AGENTS.md', 'echo "$(printf %s ${v:-\\}(})"'),
    ('echo "$(printf %s ${v:-$\'\\\'(\'})" && cat AGENTS.md', 'echo "$(printf %s ${v:-$\'\\\'(\'})"'),
    ('echo "$(printf %s ${v:-"$\'("})" && cat AGENTS.md', 'echo "$(printf %s ${v:-"$\'("})"'),
], ids=["continued-line-before-comment", "paren-in-expansion", "nested-expansion", "quoted-brace-in-expansion", "open-test-bracket",
        "escaped-brace-in-expansion", "ansi-c-string-in-expansion", "dollar-apostrophe-in-a-string-in-expansion"])
def test_a_substitution_in_a_string_leaves_the_walk_as_it_found_it(command, first):  # #1395
    assert split_commands(command) == [(first, "&&"), ("cat AGENTS.md", "")]


@pytest.mark.parametrize("default", ["$(printf })", "`printf }`", '"$(printf })"', '"`printf }`"', "'$('", "$(printf '}')"],
                         ids=["substitution", "backticks", "quoted-substitution", "quoted-backticks", "single-quoted", "quoted-brace-in-substitution"])
def test_a_brace_in_a_substitution_in_an_expansion_does_not_close_it(default):  # #1395
    command = f"echo $(echo ${{v:-{default}}}; printf x) && printf DONE"
    assert split_commands(command) == [(f"echo $(echo ${{v:-{default}}}; printf x)", "&&"), ("printf DONE", "")]


@pytest.mark.parametrize("default", ["$(printf '(')", "$(printf ')')", 'a$(printf ")")', "$(printf \\()", "$(printf \\))"],
                         ids=["quoted-open", "quoted-close", "double-quoted-close", "escaped-open", "escaped-close"])
def test_a_parenthesis_in_a_substitution_in_an_expansion_is_no_nesting_level(default):  # #1395
    command = f"echo $(echo ${{v:-{default}}}; printf x) && printf DONE"
    assert split_commands(command) == [(f"echo $(echo ${{v:-{default}}}; printf x)", "&&"), ("printf DONE", "")]


@pytest.mark.parametrize("command, first", [
    ('echo "$("$BIN" --version)" && x', 'echo "$("$BIN" --version)"'),
    ('echo "$(echo "say \\"hi\\"")" && x', 'echo "$(echo "say \\"hi\\"")"'),
    ("echo 'C:\\' && x", "echo 'C:\\'"),
], ids=["quote-after-opener", "escaped-quote-in-inner-string", "backslash-ends-single-quotes"])
def test_a_string_ends_where_the_shell_ends_it(command, first):  # #1395
    assert split_commands(command) == [(first, "&&"), ("x", "")]


@pytest.mark.parametrize("opener, word", [('<<E"$("', "E$("), ('<<"a"E"$("', "aE$("), ('<<-E"$("', "E$("), ('<<- E"$("', "E$(")])
def test_a_heredoc_delimiter_word_of_several_pieces_has_no_substitution(opener, word):  # #1395
    parts = split_commands(f"cat {opener}\nbody\n{word}\ncat AGENTS.md\n")
    assert [seg for seg, _ in parts] == [f"cat <<{opener.lstrip('<-').lstrip()}", "cat AGENTS.md"]


def test_a_newline_in_a_substitution_outside_quotes_is_unchanged():  # #1395
    assert split_commands('echo "$(a\nb)" && x') == [('echo "$(a\nb)"', "&&"), ("x", "")]
    assert split_commands('echo "$(a)"\nb') == [('echo "$(a)"', "\n"), ("b", "")]


@pytest.mark.parametrize("quoted", ['"a\n#b"', "'a\n#b'", '"$(echo "a\n#b")"'])
def test_the_prefilter_strips_a_heredoc_body_after_a_string_over_lines(quoted):  # #1395: passes on main too
    command = f'echo "$(echo {quoted})"' + HEREDOC
    assert _without_heredoc_bodies(command) == f'echo "$(echo {quoted})" <<EOF\ncat AGENTS.md\n'
