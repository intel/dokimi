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


def test_a_newline_in_a_substitution_outside_quotes_is_unchanged():  # #1395
    assert split_commands('echo "$(a\nb)" && x') == [('echo "$(a\nb)"', "&&"), ("x", "")]
    assert split_commands('echo "$(a)"\nb') == [('echo "$(a)"', "\n"), ("b", "")]


@pytest.mark.parametrize("quoted", ['"a\n#b"', "'a\n#b'", '"$(echo "a\n#b")"'])
def test_the_prefilter_strips_a_heredoc_body_after_a_string_over_lines(quoted):  # #1395: passes on main too
    command = f'echo "$(echo {quoted})"' + HEREDOC
    assert _without_heredoc_bodies(command) == f'echo "$(echo {quoted})" <<EOF\ncat AGENTS.md\n'
