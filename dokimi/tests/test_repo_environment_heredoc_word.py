# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The hook-risk reader takes a heredoc delimiter word of several pieces as the shell does (#1378); test_repo_environment is at its length baseline."""

from __future__ import annotations

import pytest

from dokimi.repos.environment.risks import _heredoc_bodies, _segments


@pytest.mark.parametrize(("start", "closer"), [
    ('bash <<EOF"-END"', "EOF-END"), ("bash <<'EOF'-END", "EOF-END"), ('bash <<-EOF"x"y', "EOFxy"),
    ('bash <<"EOF"', "EOF"), ("bash <<EOF", "EOF"), ("bash <<EOF-END", "EOF-END"),
])
def test_a_heredoc_word_of_several_pieces_closes_on_its_text_without_quotes(start, closer):
    got = _segments(f"{start}\nrm -rf /\n{closer}\nnpm ci\n")
    assert [["npm", "ci"], ["rm", "-rf", "/"]] == [argv for argv in got if argv[0] in ("rm", "npm")]


@pytest.mark.parametrize("shift", ["echo $((1 << 2))", "((x = 1 << 2))", "echo $((1 << 2)) $((3 << 4))"])
def test_a_shift_in_arithmetic_opens_no_heredoc(shift):
    got = _segments(f"{shift}\nbash <<EOF\nrm -rf /\nEOF\n")
    assert ["rm", "-rf", "/"] in got


@pytest.mark.parametrize(("text", "blanked"), [
    ("((1 << 2))", " " * 10),
    ("(())", " " * 4),
    ("))((1))", "))" + " " * 5),  # a closer before the opener is no end
    ("a)) $((1 << 2)) b $((3 << 4)) c", "a)) $" + " " * 10 + " b $" + " " * 10 + " c"),
    ("echo ((x\nfoo))\n((y))", "echo ((x\nfoo))\n" + " " * 5),  # an arithmetic expression ends on its own line; an unclosed one blanks nothing
    ("echo 1 << 2", "echo 1 << 2"),
])
def test_arithmetic_is_blanked_line_by_line_with_the_offsets_kept(text, blanked):
    from dokimi.repos.environment.risks import _without_arithmetic

    assert _without_arithmetic(text) == blanked


@pytest.mark.parametrize("script", [
    "cat <<'EOF '\nbody\nEOF \nbash <<END\nrm -rf /\nEND\n",  # the delimiter owns its trailing space
    "cat <<' EOF'\nbody\n EOF\nbash <<END\nrm -rf /\nEND\n",  # and its leading one
    "cat <<EOF\nbody\nEOF \nbash <<END\nrm -rf /\nEND\n",  # a closing line with a stray trailing space still closes a plain word
])
def test_a_heredoc_closes_on_a_line_equal_to_its_delimiter_with_its_spaces(script):
    assert ["rm", "-rf", "/"] in _segments(script)


def test_a_heredoc_word_that_is_one_quoted_piece_keeps_the_quotes_inside_it():
    text = "bash <<'a\"b\"c'\nrm -rf /\na\"b\"c\n"
    assert _heredoc_bodies(text, {'a"b"c': [True]}) == ["rm -rf /"]
