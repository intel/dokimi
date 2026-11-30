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


def test_a_heredoc_word_that_is_one_quoted_piece_keeps_the_quotes_inside_it():
    text = "bash <<'a\"b\"c'\nrm -rf /\na\"b\"c\n"
    assert _heredoc_bodies(text, {'a"b"c': [True]}) == ["rm -rf /"]
