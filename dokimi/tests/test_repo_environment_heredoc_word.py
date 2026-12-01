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


@pytest.mark.parametrize(("start", "closer"), [
    ('<<EOF" END"', "EOF END"), ("<<'A B'", "A B"), ('<<"A,B"', "A,B"), ("<<A'+'B", "A+B"), ("<<'ÄB'", "ÄB"),
    ("<< 'A B'", "A B"), ("<<-'A B'", "A B"), ("<<'1 2'", "1 2"),
])
def test_a_delimiter_with_quoted_blanks_or_punctuation_ends_the_heredoc_at_both_stages(start, closer):
    data = _segments(f"cat {start}\nrm -rf /\n{closer}\nnpm ci\n")
    assert [["npm", "ci"]] == [argv for argv in data if argv[0] in ("rm", "npm")]  # the tokenizer holds a body of a command that is no shell as data
    fed = _segments(f"bash {start}\nrm -rf /\n{closer}\nnpm ci\n")
    assert [["npm", "ci"], ["rm", "-rf", "/"]] == [argv for argv in fed if argv[0] in ("rm", "npm")]  # the body of a shell comes after the commands of the text
    piped = _segments(f"cat {start} | bash\nrm -rf /\n{closer}\nnpm ci\n")
    assert ["rm", "-rf", "/"] in piped


def test_a_tab_indented_closer_closes_a_dash_heredoc_whose_word_ends_in_a_space():
    got = _segments("cat <<-'EOF '\n\tbody\n\tEOF \nbash <<END\nnpm ci\nEND\n")
    assert ["npm", "ci"] in got


@pytest.mark.parametrize(("word", "decoy"), [("A  B", "A B"), ("A\tB", "A B"), ("A B", "A  B"), ("A B", "A\tB")])
def test_a_body_line_that_differs_from_the_delimiter_in_its_blanks_does_not_close_the_heredoc(word, decoy):
    got = _segments(f"cat <<'{word}'\n{decoy}\nnpm ci\n{word}\necho done\n")
    assert [["cat", f"<<{word}"], ["echo", "done"]] == got


@pytest.mark.parametrize("shift", ["echo $((1 << 2))", "((x = 1 << 2))", "echo $((1 << 2)) $((3 << 4))"])
def test_a_shift_in_arithmetic_opens_no_heredoc(shift):
    got = _segments(f"{shift}\nbash <<EOF\nrm -rf /\nEOF\n")
    assert ["rm", "-rf", "/"] in got


@pytest.mark.parametrize("script", [
    "echo $((\n1 << 2\n))\nbash <<EOF\nrm -rf /\nEOF\n",  # arithmetic over lines
    "echo '(('; bash <<EOF; echo '))'\nrm -rf /\nEOF\n",  # parentheses in quoted words around a real heredoc
    "echo \"((\" ; bash <<EOF; echo \"))\"\nrm -rf /\nEOF\n",
    "echo 'start\n((';\nbash <<EOF\nrm -rf /\nEOF\necho '))'\n",  # a quoted word over lines holds the parentheses
    "echo \"$((1 << 2))\"\nbash <<EOF\nrm -rf /\nEOF\n",  # arithmetic inside double quotes
    "cat <<DATA\na (( b\nDATA\nbash <<EOF\nrm -rf /\nEOF\necho '))'\n",  # parentheses in the data of an earlier heredoc
    "echo $((1 << n))\nbash <<EOF\nrm -rf /\nEOF\n",  # a shift by a name
    "echo '1 << 2'; echo $'a\\'<< Q'\nbash <<EOF\nrm -rf /\nEOF\n",  # a quoted start
    "# << X\nbash <<EOF\nrm -rf /\nEOF\n",  # a comment
])
def test_a_start_that_opens_no_heredoc_hides_no_real_heredoc_after_it(script):
    assert ["rm", "-rf", "/"] in _segments(script)


def test_a_start_with_no_closing_line_has_no_body_and_the_starts_after_it_are_read():
    text = "echo $((1 << 2))\nbash <<EOF\nrm -rf /\nEOF\n"
    assert _heredoc_bodies(text, {"2": [False], "EOF": [True]}) == ["rm -rf /"]


@pytest.mark.parametrize("script", [
    "bash <<EOF\nrm -rf /\n", "cat <<A\nbash <<B\nrm -rf /\nB\n",
    "cat << A\nbash <<B\nrm -rf /\nB\n",  # the opener's word is apart from its `<<`
    "cat <<A; bash <<B\nrm -rf /\nB\n",  # the second start is queued on the opener line of the unterminated one
    "cat <<A; cat << B\nB\nA\nbash <<C\nrm -rf /\nC\n",  # the second heredoc's line `B` is the first one's body, so it has no closing line
])
def test_an_unterminated_heredoc_is_no_command_and_holds_what_follows_as_data(script):
    assert ["rm", "-rf", "/"] not in _segments(script)


@pytest.mark.parametrize("script", [
    "cat <<A; bash <<B\nx\nA\nrm -rf /\nB\n",  # two starts on one line, the first closed: the second takes its body
    'cat <<A; bash <<B\n"\nA\n# "\nrm -rf /\nB\n',  # a stray quote in the first body and a comment: the tokenizer's quote spans A's closing line
    "cat <<A; bash <<B\n'\nA\nrm -rf / # '\nB\n",
    "echo '<<A'; bash <<B\nrm -rf /\nB\n",  # a quoted start opens nothing
    "echo 'x <<A'; bash <<B\nrm -rf /\nB\n",  # also after a space in the quotes
    "echo $((1 << 2))\nbash <<EOF\nrm -rf /\n2\nEOF\n",  # a shift whose operand is also a line of the body
    "echo $((1 << EOF))\nbash <<EOF\nrm -rf /\nEOF\n",
    "let x=1<<2\nbash <<EOF\nrm -rf /\nEOF\n",  # no space before the `<<`: a shift
    "cat <<A\ncat <<B\nA\nbash <<C\nrm -rf /\nC\n",  # a start in the body of an earlier heredoc is data
    "cat <<'EOF '\nbody\nEOF \nbash <<END\nrm -rf /\nEND\n",  # the delimiter owns its trailing space
    "cat <<' EOF'\nbody\n EOF\nbash <<END\nrm -rf /\nEND\n",  # and its leading one
    "cat <<EOF\nbody\nEOF \nbash <<END\nrm -rf /\nEND\n",  # a closing line with a stray trailing space still closes a plain word
])
def test_a_heredoc_closes_on_a_line_equal_to_its_delimiter_with_its_spaces(script):
    assert ["rm", "-rf", "/"] in _segments(script)


def test_a_blank_body_is_no_script():
    assert _heredoc_bodies("bash <<EOF\n\nEOF\n", {"EOF": [True]}) == []


def test_a_heredoc_word_that_is_one_quoted_piece_keeps_the_quotes_inside_it():
    text = "bash <<'a\"b\"c'\nrm -rf /\na\"b\"c\n"
    assert _heredoc_bodies(text, {'a"b"c': [True]}) == ["rm -rf /"]
