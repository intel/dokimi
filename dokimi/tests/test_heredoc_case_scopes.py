# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``)`` of a ``case`` pattern in a ``$(...)`` closes no substitution, so a quote after it is still the substitution's own (#1233).

The readers of a heredoc opener (``shell.split_commands``, the heredoc strip of ``shell_walk`` and the prefilter's ``_without_heredoc_bodies``) must keep the commands after it.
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


CASE_LINES = [
    pytest.param("""echo "$(case x in x) printf '%s' "<<EOF";; esac)\"""", id="a pattern ends in a )"),
    pytest.param("""echo "$(case x in (x) printf '%s' "<<EOF";; esac)\"""", id="a parenthesised pattern balances"),
    pytest.param("""echo "$(case x in x) case y in y) printf '%s' "<<EOF";; esac;; esac)\"""", id="a case in a case"),
    pytest.param("""echo "$(case x in x) case y in y) :;; esac;; z) printf '%s' "<<EOF";; esac)\"""", id="a pattern after the inner esac still ends in a )"),
    pytest.param("""echo "$(case x in x) echo esac "<<EOF";; esac)\"""", id="esac as an argument ends nothing"),
    pytest.param("""echo "$(if true; then case x in x) printf '%s' "<<EOF";; esac; fi)\"""", id="a case after then"),
    pytest.param("""echo "$(printf '%s' "<<EOF")\"""", id="no case: the quotes of a substitution are its own"),
    pytest.param("""echo "$(case x in x) esac/tool;; y) printf '%s' "<<EOF";; esac)\"""", id="esac/tool is a command, not the keyword"),
    pytest.param("""echo "$(case esac in (esac) printf '%s' "<<EOF";; esac)\"""", id="a parenthesised pattern named esac"),
    pytest.param("""echo "$(case x in x) :;; (esac) printf '%s' "<<EOF";; esac)\"""", id="a parenthesised pattern named esac after a ;;"),
    pytest.param("""echo "$(case x in a|esac) printf '%s' "<<EOF";; esac)\"""", id="a pattern named esac after a |"),
    pytest.param("""echo "$(echo \\\\\ncase x in x) printf '%s' "<<EOF";; esac)\"""", id="a case after an escaped backslash and a newline is a command"),
    pytest.param("""echo "$(true\ncase x in x) printf '%s' "<<EOF";; esac)\"""", id="a case after a plain newline is a command"),
    pytest.param("""echo "$(\ncase x in x) printf '%s' "<<EOF";; esac)\"""", id="a case on the line after the $( is a command"),
]


@pytest.mark.parametrize("line", CASE_LINES)
def test_a_quote_in_a_substitution_hides_the_heredoc_opener_after_a_case_pattern(line: str) -> None:
    text = f"{line}\ncat AGENTS.md\n"
    assert _split(text) == [line, "cat AGENTS.md"]
    assert _walk(text) == text
    assert _without_heredoc_bodies(text) == text


@pytest.mark.parametrize("lead", ["if x; then", "if x; then :; else", "if x; then :; elif y; then", "while x; do", "until x; do", "while", "true;", "true;    ", "true\t;\t"])
def test_a_case_after_a_keyword_or_a_separator_starts_a_command(lead: str) -> None:
    line = f"""echo "$({lead} case x in x) printf '%s' "<<EOF";; esac)\""""
    text = f"{line}\ncat AGENTS.md\n"
    assert _split(text) == [line, "cat AGENTS.md"]
    assert _walk(text) == text
    assert _without_heredoc_bodies(text) == text


def test_an_operator_without_a_word_opens_no_heredoc_in_the_prefilter() -> None:
    assert _without_heredoc_bodies("echo <<\nls\n") == "echo <<\nls\n"


def test_a_heredoc_after_the_esac_of_a_substitution_is_opened() -> None:
    line = 'echo "$(case x in x) :;; esac)" <<EOF'
    text = f"{line}\nbody\nEOF\nls\n"
    assert _split(text) == [line, "ls"]
    assert _walk(text) == 'echo "$(case x in x) :;; esac)" \nls\n'
    assert _without_heredoc_bodies(text) == f"{line}\nls\n"


NOT_A_CASE_KEYWORD = [
    pytest.param('echo "$(case=1)"', id="case= is an assignment"),
    pytest.param('echo "$(echo then case)"', id="case closing the substitution after then"),
    pytest.param('echo "$(echo then case x)"', id="case after then as an argument"),
    pytest.param('echo "$(echo do case x)"', id="case after do as an argument"),
    pytest.param('echo "$(echo if else case x)"', id="case after two keywords as arguments"),
    pytest.param('echo "$(case x in\ncase) :;;\nesac)"', id="a pattern named case on a line of its own"),
    pytest.param('echo "$(case x in\nesac) :;;\nesac)"', id="a pattern named esac"),
    pytest.param('echo "$(case x in x) case=1;; esac)"', id="an assignment in a clause"),
    pytest.param('echo "$(case x in x) :;;\ncase) :;;\nesac)"', id="a pattern named case after a ;;"),
    pytest.param('echo "$(case x in x) :;;\ncase | y) :;;\nesac)"', id="a pattern case before a | after a ;;"),
    pytest.param('echo "$(case x in\ncase | y) :;;\nesac)"', id="a pattern case before a | after in"),
    pytest.param('echo "$(case x in x) :;; esac; case y in y) :;; esac)"', id="two cases in a row"),
    pytest.param('echo "$(case x in x) : ;& case | y) :;; esac)"', id="a pattern case after a ;&"),
    pytest.param('echo "$(case x in x) : ;;& case | y) :;; esac)"', id="a pattern case after a ;;&"),
    pytest.param('echo "$(echo \\\ncase x)"', id="a case after a line continuation is an argument"),
    pytest.param('echo "$(echo \\\n\\\ncase x)"', id="a case after two line continuations is an argument"),
    pytest.param('echo "$(echo \\\n  \\\n\\\ncase x)"', id="a case after three line continuations is an argument"),
    pytest.param('echo "$(case x in x) : ;& esac)"', id="esac after a ;&"),
    pytest.param('echo "$(case x in x) : ;;& esac)"', id="esac after a ;;&"),
]


@pytest.mark.parametrize("line", NOT_A_CASE_KEYWORD)
def test_a_word_that_is_no_case_keyword_opens_no_case_scope_before_a_real_heredoc(line: str) -> None:
    text = f"{line} <<EOF\ncat DECOY.md\nEOF\ncat AGENTS.md\n"
    assert _split(text) == [f"{line} <<EOF", "cat AGENTS.md"]
    assert _walk(text) == f"{line} \ncat AGENTS.md\n"
    assert _without_heredoc_bodies(text) == f"{line} <<EOF\ncat AGENTS.md\n"


def test_a_backslash_ending_a_comment_continues_nothing_so_the_case_after_it_is_a_command() -> None:
    line = "echo \"$( # comment \\\ncase x in x) printf '%s' \"<<EOF\";; esac)\""
    text = f"{line}\ncat AGENTS.md\n"
    assert _walk(text) == text
    assert _without_heredoc_bodies(text) == text


def test_a_backslash_after_a_quoted_hash_still_continues_the_line() -> None:
    line = 'echo "$(echo "#" \\\ncase x)"'
    text = f"{line} <<EOF\ncat DECOY.md\nEOF\ncat AGENTS.md\n"
    assert _without_heredoc_bodies(text) == f"{line} <<EOF\ncat AGENTS.md\n"


@pytest.mark.parametrize("quoted", ['"a\n#b"', "'a\n#b'"])
def test_a_hash_in_a_quote_that_began_on_an_earlier_line_is_no_comment_so_a_continued_case_is_an_argument(quoted: str) -> None:
    line = f'echo "$(echo {quoted} \\\ncase x)"'
    text = f"{line} <<EOF\ncat DECOY.md\nEOF\ncat AGENTS.md\n"
    assert _walk(text) == f"{line} \ncat AGENTS.md\n"


def test_the_prefilter_and_split_commands_read_a_hash_in_a_single_quote_of_an_earlier_line_as_no_comment() -> None:
    line = "echo \"$(echo 'a\n#b' \\\ncase x)\""
    text = f"{line} <<EOF\ncat DECOY.md\nEOF\ncat AGENTS.md\n"
    assert _without_heredoc_bodies(text) == f"{line} <<EOF\ncat AGENTS.md\n"
    assert _split(text) == [f"{line} <<EOF", "cat AGENTS.md"]


@pytest.mark.parametrize("lead", ["then", "then  \\\n"])
def test_a_backslash_ending_a_comment_continues_nothing_so_a_case_after_a_keyword_is_a_command(lead: str) -> None:
    line = f"""echo "$(if true; # comment \\\n{lead} case x in x) printf '%s' "<<EOF";; esac; fi)\""""
    text = f"{line}\ncat AGENTS.md\n"
    assert _split(text) == [line, "cat AGENTS.md"]
    assert _walk(text) == text
    assert _without_heredoc_bodies(text) == text


def test_a_comment_ending_in_a_backslash_before_continued_lines_and_a_case_starts_a_command() -> None:
    line = "echo \"$( # comment \\\n\\\ncase x in x) printf '%s' \"<<EOF\";; esac)\""
    text = f"{line}\ncat AGENTS.md\n"
    assert _walk(text) == text
    assert _without_heredoc_bodies(text) == text


def test_a_case_in_a_clause_of_a_case_closes_with_its_own_esac() -> None:
    line = 'echo "$(case x in x) case y in y) :;; esac;; esac)"'
    text = f"{line} <<EOF\ncat DECOY.md\nEOF\ncat AGENTS.md\n"
    assert _split(text) == [f"{line} <<EOF", "cat AGENTS.md"]


def test_case_as_an_argument_opens_no_case() -> None:
    line = 'echo "$(echo case)" <<EOF'
    text = f"{line}\nbody\nEOF\nls\n"
    assert _split(text) == [line, "ls"]
    assert _walk(text) == 'echo "$(echo case)" \nls\n'
    assert _without_heredoc_bodies(text) == f"{line}\nls\n"


COMMIT = "git commit -m \"$(cat <<'EOF'\nfix: don't drop it\nEOF\n)\""


@pytest.mark.parametrize("join", ["\n", " && "], ids=["on the next line", "after && on the same line"])
def test_an_apostrophe_in_a_heredoc_of_a_quoted_substitution_hides_no_later_heredoc(join: str) -> None:
    text = f"{COMMIT}{join}cat > notes.md <<'X'\ncat DECOY.md\nX\ncat AGENTS.md\n"
    assert _split(text)[-1] == "cat AGENTS.md"
    assert "DECOY" not in _walk(text)
    assert _without_heredoc_bodies(text) == f"git commit -m \"$(cat <<'EOF'\n)\"{join}cat > notes.md <<'X'\ncat AGENTS.md\n"
