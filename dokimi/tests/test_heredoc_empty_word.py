# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A heredoc whose delimiter is the empty word (``<<''``, ``<<""``) is closed by an empty line (#1381).

The three readers of a heredoc opener (``shell.split_commands``, the heredoc strip of ``shell_walk`` and the prefilter's ``_without_heredoc_bodies``) agree with bash: the body runs to the first empty line, or to the end.
"""

from __future__ import annotations

import pytest

from dokimi.context import shell
from dokimi.context.prefilter import _without_heredoc_bodies
from dokimi.repos import shell_walk


def _split(text: str) -> list[str]:
    return [command for command, _ in shell.split_commands(text)]


def _walk(text: str) -> str:
    return shell_walk._HEREDOC.sub(lambda m: m.group(3), text)


@pytest.mark.parametrize("quotes", ["''", '""'])
def test_the_body_of_an_empty_word_runs_to_the_end_without_an_empty_line(quotes: str) -> None:
    text = f"cat <<{quotes}\nls\n"
    assert _split(text) == [f"cat <<{quotes}"]
    assert _walk(text) == "cat "
    assert _without_heredoc_bodies(text) == f"cat <<{quotes}"


@pytest.mark.parametrize("quotes", ["''", '""'])
def test_an_empty_line_closes_the_heredoc_of_an_empty_word(quotes: str) -> None:
    text = f"cat <<{quotes}\nls\n\nrm x\n"
    assert _split(text) == [f"cat <<{quotes}", "rm x"]
    assert _walk(text) == "cat \nrm x\n"
    assert _without_heredoc_bodies(text) == f"cat <<{quotes}\nrm x\n"


def test_an_empty_line_right_after_the_opener_is_an_empty_body() -> None:
    text = "cat <<''\n\nrm x\n"
    assert _split(text) == ["cat <<''", "rm x"]
    assert _walk(text) == "cat \nrm x\n"
    assert _without_heredoc_bodies(text) == "cat <<''\nrm x\n"


def test_an_empty_body_in_a_substitution_is_cut_from_the_command() -> None:
    assert _split("echo \"$(cat <<''\n\n)\"\nrm x") == ["echo \"$(cat <<''\n)\"", "rm x"]


@pytest.mark.parametrize("quotes", ["''", '""'])
def test_an_empty_body_is_closed_at_the_line_after_the_opener_not_a_later_blank_line(quotes: str) -> None:
    text = f"cat <<{quotes}\n\nsed -i s/x/y/ f\n\necho done\n"
    assert _split(text) == [f"cat <<{quotes}", "sed -i s/x/y/ f", "echo done"]
    assert _walk(text) == "cat \nsed -i s/x/y/ f\n\necho done\n"
    assert _without_heredoc_bodies(text) == f"cat <<{quotes}\nsed -i s/x/y/ f\n\necho done\n"


@pytest.mark.parametrize(("opener", "blank"), [("<<''", " "), ("<<''", "\t \t"), ("<<-''", " \t"), ("<<-''", "  ")])
def test_a_line_with_a_space_does_not_close_the_heredoc_of_an_empty_word(opener: str, blank: str) -> None:
    text = f"cat {opener}\npayload\n{blank}\ncat secret.txt\n\n"
    assert _split(text) == [f"cat {opener.replace('-', '')}"]
    assert _walk(text) == "cat \n"
    assert _without_heredoc_bodies(text) == f"cat {opener}\n"


@pytest.mark.parametrize(("opener", "blank"), [("<<''", " "), ("<<-''", " \t")])
def test_a_line_with_a_space_leaves_the_empty_word_unclosed_when_no_empty_line_follows(opener: str, blank: str) -> None:
    text = f"cat {opener}\npayload\n{blank}\ncat secret.txt"
    assert _split(text) == [f"cat {opener.replace('-', '')}"]
    assert _walk(text) == "cat "
    assert _without_heredoc_bodies(text) == f"cat {opener}"


def test_a_tab_only_line_closes_the_heredoc_of_an_empty_word_with_a_dash() -> None:
    text = "cat <<-''\nls\n\t\nrm x\n"
    assert _split(text) == ["cat <<''", "rm x"]
    assert _walk(text) == "cat \nrm x\n"
    assert _without_heredoc_bodies(text) == "cat <<-''\nrm x\n"


def test_a_word_of_two_empty_pieces_is_the_empty_word() -> None:
    text = "cat <<''\"\"\nls\n\nrm x\n"
    assert _split(text) == ['cat <<\'\'""', "rm x"]
    assert _walk(text) == "cat \nrm x\n"
    assert _without_heredoc_bodies(text) == "cat <<''\"\"\nrm x\n"


@pytest.mark.parametrize("text", ["cat <<", "cat <<<''\nls\n\nrm x\n"])
def test_no_word_and_a_here_string_open_no_heredoc(text: str) -> None:
    assert _split(text) == [line for line in text.split("\n") if line]
    assert _walk(text) == text
    assert _without_heredoc_bodies(text) == text


def test_a_word_that_is_not_empty_keeps_its_closing_line() -> None:
    text = "cat <<'EOF'\nls\n\nrm x\nEOF\nsed -i s/x/y/ f\n"
    assert _split(text) == ["cat <<'EOF'", "sed -i s/x/y/ f"]
    assert _walk(text) == "cat \nsed -i s/x/y/ f\n"
    assert _without_heredoc_bodies(text) == "cat <<'EOF'\nsed -i s/x/y/ f\n"
