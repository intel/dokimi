# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`trace consistency` reads one Bash call as the commands it runs (dokimi.context.shell)."""

from __future__ import annotations

import json
import re
from functools import partial

import pytest

from dokimi.context import shell
from dokimi.context.consistency import (Matcher, apply_outcomes, check_contract, load_outcomes, parse_contract,
                                        parse_run, profile, run_from_events, _events)
from dokimi.context.shell import program, split_commands, written, written_files
from tests.growth_timing import GROWTH_LIMIT, growth


def _steps(command: str) -> list[tuple[str, str]]:
    return [(e.kind, e.action) for e in _events("Bash", {"command": command})]


@pytest.mark.parametrize("command, steps", [
    ("for f in a b; do black $f; done", [("Bash:black", "Bash:black(black $f)")]),
    ("for f in a; do black x; done", [("Bash:black", "Bash:black(black x)")]),
    ("if [ -f x ]; then make; fi", [("Bash:make", "Bash:make(make)")]),
    ("if pytest -q; then make; fi", [("Bash:pytest", "Bash:pytest(pytest -q)"), ("Bash:make", "Bash:make(make)")]),
    ("(cd sub && pytest -q)", [("Bash:pytest", "Bash:pytest(pytest -q)")]),
    ("# note && x\npytest", [("Bash:pytest", "Bash:pytest(pytest)")]),
    (r"find . -name '*.pyc' -exec rm {} \; -print",
     [("Bash:find", r"Bash:find(find . -name '*.pyc' -exec rm {} \; -print)")]),
    (r"echo a\;b; ls", [("Bash:echo", r"Bash:echo(echo a\;b)"), ("Bash:ls", "Bash:ls(ls)")]),
    ("echo don\\'t; ls", [("Bash:echo", "Bash:echo(echo don\\'t)"), ("Bash:ls", "Bash:ls(ls)")]),
    ("x=$(echo a && echo b); pytest", [("Bash:pytest", "Bash:pytest(pytest)")]),
    ("x=$(git rev-parse HEAD; ls) && pytest", [("Bash:pytest", "Bash:pytest(pytest)")]),
    ("X=$(git rev-parse HEAD) && pytest", [("Bash:pytest", "Bash:pytest(pytest)")]),
    ("echo `a; b`; ls", [("Bash:echo", "Bash:echo(echo `a; b`)"), ("Bash:ls", "Bash:ls(ls)")]),
    ("make & pytest", [("Bash:make", "Bash:make(make)"), ("Bash:pytest", "Bash:pytest(pytest)")]),
    ("make 2>&1 && pytest", [("Bash:make", "Bash:make(make 2>&1)"), ("Bash:pytest", "Bash:pytest(pytest)")]),
    ("case $x in a) make ;; b) ls ;; esac", [("Bash:make", "Bash:make(make)"), ("Bash:ls", "Bash:ls(ls)")]),
    ("case $x in\n a) make ;;\n b) ls ;;\nesac", [("Bash:make", "Bash:make(make)"), ("Bash:ls", "Bash:ls(ls)")]),
    ("(cd build && make) 2>&1 | tail -5", [("Bash:make", "Bash:make(make 2>&1 | tail -5)")]),
    ("(cd sub; pytest) > log.txt", [("Bash:pytest", "Bash:pytest(log.txt)")]),
    ("[[ -n $x && -f y ]] && pytest", [("Bash:pytest", "Bash:pytest(pytest)")]),
    ("for ((i=0; i<3; i++)); do pytest; done", [("Bash:pytest", "Bash:pytest(pytest)")]),
    ("(( n++ )); pytest", [("Bash:pytest", "Bash:pytest(pytest)")]),
    ("command -v pytest", [("Bash:command", "Bash:command(command -v pytest)")]),
    ("for f in a b; do case $f in a) pytest ;; esac; done", [("Bash:pytest", "Bash:pytest(pytest)")]),
    ("if x; then case $x in a) pytest ;; esac; fi", [("Bash:x", "Bash:x(x)"), ("Bash:pytest", "Bash:pytest(pytest)")]),
    ("case $x in a) make ;; b) (cd x && pytest) ;; esac", [("Bash:make", "Bash:make(make)"),
                                                          ("Bash:pytest", "Bash:pytest(pytest)")]),
    ("case $x in a) make ;; esac; (cd b && pytest)", [("Bash:make", "Bash:make(make)"),
                                                     ("Bash:pytest", "Bash:pytest(pytest)")]),
    ("case $x in a) case $y in b) make ;; esac ;; c) ls ;; esac", [("Bash:make", "Bash:make(make)"),
                                                                   ("Bash:ls", "Bash:ls(ls)")]),
    ("command -pv pytest", [("Bash:command", "Bash:command(command -pv pytest)")]),
    ("command pytest -q", [("Bash:pytest", "Bash:pytest(command pytest -q)")]),
    ("timeout 300 pytest", [("Bash:pytest", "Bash:pytest(timeout 300 pytest)")]),
    ("timeout -k 5 300 pytest", [("Bash:pytest", "Bash:pytest(timeout -k 5 300 pytest)")]),
    ("nohup pytest", [("Bash:pytest", "Bash:pytest(nohup pytest)")]),
    ("nice -n 10 pytest", [("Bash:pytest", "Bash:pytest(nice -n 10 pytest)")]),
    ("{ ruff check .; pytest; }", [("Bash:ruff", "Bash:ruff(ruff check .)"), ("Bash:pytest", "Bash:pytest(pytest)")]),
    ("{ make; }", [("Bash:make", "Bash:make(make)")]),
    ("{ a; b; } > f.txt", [("Bash:a", "Bash:a(a)"), ("Bash:b", "Bash:b(b)")]),
    ("sudo -u bob make test", [("Bash:make", "Bash:make(sudo -u bob make test)")]),
    ("env -u FOO make", [("Bash:make", "Bash:make(env -u FOO make)")]),
    ("uv run --with rich pytest", [("Bash:pytest", "Bash:pytest(uv run --with rich pytest)")]),
    ("time -p pytest", [("Bash:pytest", "Bash:pytest(time -p pytest)")]),
    ("time -f %e pytest", [("Bash:pytest", "Bash:pytest(time -f %e pytest)")]),
    ("time --format %e pytest", [("Bash:pytest", "Bash:pytest(time --format %e pytest)")]),
    ("uv run --extra dev pytest", [("Bash:pytest", "Bash:pytest(uv run --extra dev pytest)")]),
    ("uv run --group dev pytest", [("Bash:pytest", "Bash:pytest(uv run --group dev pytest)")]),
    ("uv run -p 3.11 -w rich pytest", [("Bash:pytest", "Bash:pytest(uv run -p 3.11 -w rich pytest)")]),
    ("uv run --package x --with-requirements r.txt pytest",
     [("Bash:pytest", "Bash:pytest(uv run --package x --with-requirements r.txt pytest)")]),
    ("sudo --user bob make", [("Bash:make", "Bash:make(sudo --user bob make)")]),
    ("env --unset FOO make", [("Bash:make", "Bash:make(env --unset FOO make)")]),
    ("timeout --signal KILL 5 make", [("Bash:make", "Bash:make(timeout --signal KILL 5 make)")]),
    ("timeout --kill-after 5 300 make", [("Bash:make", "Bash:make(timeout --kill-after 5 300 make)")]),
    ("nice --adjustment 5 make", [("Bash:make", "Bash:make(nice --adjustment 5 make)")]),
    ("([[ -f a && -f b ]] && pytest)", [("Bash:pytest", "Bash:pytest(pytest)")]),
    ('(grep ")" f && make)', [("Bash:grep", 'Bash:grep(grep ")" f)'), ("Bash:make", "Bash:make(make)")]),
    ("make $(nproc))", [("Bash:make", "Bash:make(make $(nproc))")]),
    ("command -V pytest", [("Bash:command", "Bash:command(command -V pytest)")]),
    ("command pytest -v", [("Bash:pytest", "Bash:pytest(command pytest -v)")]),
])
def test_control_syntax_and_wrappers_are_not_steps(command, steps):
    assert _steps(command) == steps


def test_a_separator_inside_quotes_or_substitution_does_not_split():
    assert [s for s, _ in split_commands("echo 'a;b' \"c && d\" $(e; f) `g; h`")] == [
        "echo 'a;b' \"c && d\" $(e; f) `g; h`"]


def test_a_chained_line_reports_the_separator_after_each_command():
    assert split_commands("a && b || c; d & e\nf") == [
        ("a", "&&"), ("b", "||"), ("c", ";"), ("d", "&"), ("e", "\n"), ("f", "")]


@pytest.mark.parametrize("body", [
    "case x in x) echo a;; esac",
    "case x in (x) echo a;; esac",
    "case x in a|b) echo a;; c) echo $(echo d) ;; esac",
    "case x in x) echo esac ')' \"esac\";; esac",
    "case x in x) echo $(case y in y) echo b;; esac);; esac",
    "case x in (a) case y in y) echo b;; esac;; (c) echo;; esac",
    "case x in (a) case y in y) echo b;; esac;; b) echo;; esac",
    "case x in\n x) echo a\n;;\nesac\n",
    "if x; then case x in x) echo;; esac; fi",
    "echo a; case x in x) echo a;; esac",
    "case x in x)case y in y) echo b;; esac;; esac",
    "case x in x)case y in y) echo b;; esac;; z) echo;; esac",
    "case x in x) echo esac;; y) echo;; esac",
    "case x in x) esac\"x\";; y) echo;; esac",
    "case x in x) echo $(echo case x in) ;; esac",
    "case x in x) echo;; esac>/dev/null",
])
def test_a_case_pattern_paren_does_not_end_a_substitution(body):
    """#1379: `split_commands`, `_mask` and `parens` end ``$(`` at the ``)`` of a ``case`` pattern."""
    command = f"echo $({body}) && rm y"
    assert split_commands(command) == [(f"echo $({body})", "&&"), ("rm y", "")]
    assert shell._mask(command) == "echo SUBST && rm y"
    assert shell.parens(command) == (0, 0)


@pytest.mark.parametrize("command", [
    "echo $(echo case x in) && rm y",
    "echo $(echo a;; esac) && rm y",
    "echo $(echo then case x in) && rm y",
    "echo $(echo $(a) case x in) && rm y",
    "echo $('a' case x in) && rm y",
    "echo $(\\a case x in) && rm y",
    "echo $(case\"x\") && rm y",
])
def test_case_and_esac_as_arguments_open_and_close_nothing(command):
    """#1379: ``case`` after a command word is an argument; an ``esac`` with no ``case`` open is one too."""
    assert split_commands(command) == [(command.split(" && ")[0], "&&"), ("rm y", "")]
    assert shell._mask(command) == "echo SUBST && rm y"


@pytest.mark.parametrize("keyword", ["if", "then", "else", "elif", "do", "while", "until", "!", "{", "time"])
def test_a_case_after_a_keyword_opens_a_case(keyword):
    """#1379: a ``case`` after a keyword starts a command, so its pattern's ``)`` is no closer."""
    command = f"echo $({keyword} case x in x) echo a;; esac) && rm y"
    assert split_commands(command) == [(command.split(" && ")[0], "&&"), ("rm y", "")]
    assert shell._mask(command) == "echo SUBST && rm y"


@pytest.mark.parametrize("command", [
    "echo $((case + 1)) && rm y",
    "echo $(echo $((case + 1))) && rm y",
    "echo $(case x in x) echo $((case + 1));; esac) && rm y",
    "echo $(case x in a|esac) echo inner;; esac) && rm y",
    "echo $(case x in a|b|esac) echo inner;; esac) && rm y",
    "echo $(case x in (a|esac) echo inner;; esac) && rm y",
    "echo $(case x in x) echo a;; a|esac) echo b;; esac) && rm y",
    "echo $(case x in x) echo a;; \\\nesac) && rm y",
    "echo $(case x in x) echo a; \\\nesac) && rm y",
])
def test_an_arithmetic_case_a_pattern_esac_and_a_continued_line_leave_the_substitution_whole(command):
    """Review of #1450: ``case`` in ``$((...))`` is a variable, an ``esac`` after ``|`` in a pattern list is a pattern, and a backslash-newline keeps the command position."""
    assert shell._mask(command) == "echo SUBST && rm y"
    assert shell.parens(command) == (0, 0)


def test_a_pattern_esac_keeps_the_substitution_in_one_command_and_a_continued_esac_the_redirect():
    pattern = "echo $(case x in a|esac) echo inner;; esac) && rm y"
    assert split_commands(pattern) == [("echo $(case x in a|esac) echo inner;; esac)", "&&"), ("rm y", "")]
    assert shell._mask("echo $((case + 1)) > out.txt") == "echo SUBST > out.txt"
    assert shell._mask("echo $(case x in x) echo a;; \\\nesac) > out.txt") == "echo SUBST > out.txt"
    assert written_files(shell._mask("echo $((case + 1)) > out.txt")) == ["out.txt"]


@pytest.mark.parametrize("command", [
    "echo $(case x in (x) echo a;; es\\\nac) > out.txt && rm y",
    "echo $(ca\\\nse x in (x) echo a;; esac) > out.txt && rm y",
    "echo $(case x i\\\nn (x) echo a;; esac) > out.txt && rm y",
    "echo $(case x in x) echo a;; e\\\ns\\\nac) > out.txt && rm y",
    "echo $(case x in (x) echo a;; es\\\n\\\nac) > out.txt && rm y",
    "echo $(ca\\\n\\\n\\\nse x in (x) echo a;; esac) > out.txt && rm y",
])
def test_a_reserved_word_continued_inside_itself_is_read_whole(command):
    """Review of #1450: a backslash-newline inside ``case``, ``in`` or ``esac`` leaves it the same word, so the substitution ends at its own ``)``."""
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"
    assert written_files(command) == ["out.txt"]
    assert [seg for seg, _ in split_commands(command)][-1] == "rm y"


@pytest.mark.parametrize("command", [
    "echo $(case x in x) :;; [[ ) echo inner;; esac) > out.txt && rm y",
    "echo $(case x in x) :;; ([[) echo inner;; esac) > out.txt && rm y",
    "echo $(case x in [[) echo inner;; esac) > out.txt && rm y",
])
def test_a_pattern_that_is_a_double_bracket_opens_no_conditional(command):
    """Review of #1450: ``[[`` where a ``case`` reads its patterns is a glob word, so the ``esac`` after it still ends the block and the substitution ends at its own ``)``."""
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"
    assert written_files(command) == ["out.txt"]
    assert [seg for seg, _ in split_commands(command)][-1] == "rm y"


@pytest.mark.parametrize("command", [
    "echo $(case x in (x) echo a;; esac\\\n) > out.txt && rm y",
    "echo $(case x in (x) echo a;; esac\\\n\\\n) > out.txt && rm y",
    "echo $(case\\\n x in (x) echo a;; esac) > out.txt && rm y",
])
def test_a_continued_line_after_a_reserved_word_is_skipped_to_find_what_follows(command):
    """Review of #1450: the character after ``case`` or ``esac`` is the one past its backslash-newlines, so ``esac`` before the closing ``)`` still ends the block."""
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"
    assert written_files(command) == ["out.txt"]
    assert [seg for seg, _ in split_commands(command)][-1] == "rm y"


@pytest.mark.parametrize("command", [
    "echo $(function'' f { case x in x) > out.txt && rm y",
    'echo $(function"" f { case x in x) > out.txt && rm y',
    "echo $(case \"x\"\\\nin in esac) > out.txt && rm y",
    "echo $(case $x\\\nin in esac) > out.txt && rm y",
    "echo $(case \"x\"\\\n\\\nin in esac) > out.txt && rm y",
])
def test_a_quoted_function_word_and_a_continued_glued_subject_leave_the_substitution_whole(command):
    """Review of #1450: ``function''`` is a command name, not the reserved word, and a backslash-newline between a quoted subject and its ``in`` does not make that ``in`` a word of its own."""
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"
    assert written_files(command) == ["out.txt"]
    assert [seg for seg, _ in split_commands(command)][-1] == "rm y"


@pytest.mark.parametrize("command", [
    "echo $( [[ x == x && case == case ]]; echo inner) > out.txt",
    "echo $( [[ case == x ]]; echo inner) > out.txt",
    "echo $( ((case + 1)); echo inner) > out.txt",
    "echo $( (( case + 1 )); echo inner) > out.txt",
    "echo $( [[ x ]]; case x in x) echo a;; esac; echo inner) > out.txt",
    "echo $(case x in x) [[ a && case ]] && echo b;; esac) > out.txt",
    "echo $([[$x; case y in y) echo a;; esac) > out.txt",
])
def test_case_in_a_conditional_or_a_bare_arithmetic_command_opens_no_block(command):
    """Review of #1450: ``case`` is an operand in ``[[ ... ]]`` and a variable in ``((...))``, so no pattern ``)`` is read from the real closer."""
    assert shell._mask(command) == "echo SUBST > out.txt"
    assert written_files(command) == ["out.txt"]
    assert shell.parens(command) == (0, 0)


@pytest.mark.parametrize("command", [
    "echo $( [[ $(case x in x) echo a;; esac) == a ]]; echo inner) > out.txt",
    "echo $( (( $(case x in x) echo a;; esac) + 1 )); echo inner) > out.txt",
    "echo $(( $(echo $((1+2))) + 1 )) > out.txt",
    "echo $(( $(case x in x) echo a;; esac) + case )) > out.txt",
    "echo $(( $(echo a) +\ncase 1 )) > out.txt",
    "echo $( $([[ x ) ; echo $(case x in x) echo a;; esac); echo inner) > out.txt",
])
def test_a_case_in_a_substitution_nested_in_a_conditional_or_arithmetic_opens_a_block(command):
    """Review of #1450: ``[[`` and ``((`` make ``case`` an operand only at their own depth, not inside a ``$(...)`` within them."""
    assert shell._mask(command) == "echo SUBST > out.txt"
    assert written_files(command) == ["out.txt"]
    assert shell.segments(command) == [command]


@pytest.mark.parametrize("command", [
    "echo $(case x in x) :;; case ) echo inner;; esac) > out.txt",
    "echo $(case x in x) :;; (case) echo inner;; esac) > out.txt",
    "echo $(case x in case) echo inner;; esac) > out.txt",
    "echo $(case x in x) :;; x) case y in y) echo a;; esac;; esac) > out.txt",
])
def test_a_pattern_named_case_opens_no_block_and_an_arm_s_case_does(command):
    """Review of #1450: a ``case`` read as a pattern is a word; the one in an arm's commands opens a block."""
    assert shell._mask(command) == "echo SUBST > out.txt"
    assert written_files(command) == ["out.txt"]


def test_a_long_word_in_an_arithmetic_substitution_is_read_in_linear_time():
    ratio, result = growth(lambda k: partial(shell._mask, "echo $((" + "a" * k + ")) > out.txt"), 500)
    assert ratio < GROWTH_LIMIT and result == "echo SUBST > out.txt"


def test_a_case_after_a_pipe_in_an_arm_is_a_command_word():
    """In an arm's commands ``|`` is a pipe: the ``case`` after it opens a block whose pattern ``)`` is no closer."""
    command = "echo $(case x in x) echo a | case y in y) echo b;; esac;; z) echo c;; esac) && rm y"
    assert shell._mask(command) == "echo SUBST && rm y"


@pytest.mark.parametrize("command", [
    "echo $(case x in x) echo a; case y in y) echo b;; esac;; z) echo c;; esac) > out.txt && rm y",
    "echo $(case x in in|esac) echo inner;; esac) > out.txt && rm y",
    "echo $(case x in x) :;; in|esac) echo inner;; esac) > out.txt && rm y",
    "echo $(case x in x) echo $(printf x) case ignored;; esac) > out.txt && rm y",
    "echo $(printf '%s' ${name%%(*}) > out.txt && rm y",
])
def test_review_of_1450_the_readers_end_the_substitution_at_its_own_paren(command):
    """A single ``;`` before a nested ``case``; a pattern named ``in``; an arm's nested ``$(...)`` before a ``case`` word; a ``(`` in ``${...}``."""
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"
    assert written_files(command) == ["out.txt"]
    assert [sep for _, sep in split_commands(command)] == ["&&", ""]


@pytest.mark.parametrize("command, file", [
    ("sed -i s/a/b/ f", "f"), ("FOO=1 sed -i s/a/b/ f", "f"), ("sudo sed -i s/a/b/ f", "f"),
    ("env FOO=1 sed -i s/a/b/ f", "f"), ("uv run sed -i s/a/b/ f", "f"), ("sed --in-place s/a/b/ f", "f"),
    ("sed -ni s/a/b/ f", "f"), ("perl -pi -e s/a/b/ src/a.py", "src/a.py"), ("perl -Mstrict -e 'print 1' foo.pl", ""),
    ("sudo tee x", "x"), ("echo hi | sudo tee x", "x"), ("echo hi | tee -a x", "x"),
    ("echo tee x", ""), ("echo tee out.txt", ""), ("sed -i s/a/b/", ""),
    ("echo x >| out.txt", "out.txt"), ("echo x > f", "f"), ("echo 3 > count.txt", "count.txt"),
    ("seq 1 10 > out.txt", "out.txt"), ("pytest 2>/dev/null", ""), ("pytest 2> err.log", ""),
    ("echo a2>/dev/null 2 > f", "f"),
    ("echo $# > out.txt", "out.txt"), ("echo ${#x} > out.txt", "out.txt"),
    ("echo hi &> out.txt", "out.txt"), ("echo hi &>> out.txt", "out.txt"), ("echo hi >& out.txt", "out.txt"),
    ("make >&2", ""), ("make 2>&1", ""), ("echo hi >&-", ""),
    ("sudo --chdir /tmp tee out.txt", "out.txt"), ("sudo --group adm tee out.txt", "out.txt"),
    ("env --chdir /tmp tee out.txt", "out.txt"), ("time --output t.txt tee out.txt", "out.txt"),
    ("timeout -s KILL 5 tee out.txt", "out.txt"),
])
def test_written_file_after_prefixes_and_flags(command, file):
    assert written(command) == file


def test_a_multi_file_in_place_edit_records_every_file():
    assert written_files("sed -i s/a/b/ a.py b.py") == ["a.py", "b.py"]
    assert [e.input.get("file_path") for e in _events("Bash", {"command": "sed -i s/a/b/ a.py b.py"})] == [
        "a.py", "b.py"]


@pytest.mark.parametrize("command, files", [
    ("sed -i --expression=s/a/b/ a.py", ["a.py"]), ("sed -i -es/a/b/ a.py", ["a.py"]),
    ("sed -i -f a.sed -f b.sed f", ["f"]), ("sed -i '' s/a/b/ a.py", ["a.py"]),
    ("sed -i s/a/b/ f > log.txt", ["f"]), ("sed -i s/a/b/ f 2>err.log", ["f"]),
    ("sed -i --file=x.sed out.txt", ["out.txt"]),
    ("sed -i --expression s/a/b/ -e s/c/d/ out.txt", ["out.txt"]),
])
def test_written_files_of_an_in_place_edit(command, files):
    assert written_files(command) == files


def test_a_hash_inside_a_word_does_not_cut_the_line_before_a_pipe():
    assert [e.masked for e in _events("Bash", {"command": "echo ${#x} | grep 1"})] == [True]


@pytest.mark.parametrize("command, parts", [
    ("echo $(echo 1 # it's\n)\ncat AGENTS.md\n", [("echo $(echo 1 # it's\n)", "\n"), ("cat AGENTS.md", "\n")]),
    ("echo `echo 1 # it's\n`\ncat AGENTS.md\n", [("echo `echo 1 # it's\n`", "\n"), ("cat AGENTS.md", "\n")]),
    ("echo `echo 1 # x` ; ls\n", [("echo `echo 1 # x`", ";"), ("ls", "\n")]),
    ("echo $(echo 1 # its\n)\ncat AGENTS.md\n", [("echo $(echo 1 # its\n)", "\n"), ("cat AGENTS.md", "\n")]),
    ("echo $(echo 1;# it's\n)\nls\n", [("echo $(echo 1;# it's\n)", "\n"), ("ls", "\n")]),
    ("echo $(echo $# ${#x} a#b)\nls\n", [("echo $(echo $# ${#x} a#b)", "\n"), ("ls", "\n")]),
    ("echo $(echo 1 # a) b\n)\nls\n", [("echo $(echo 1 # a) b\n)", "\n"), ("ls", "\n")]),
    ("echo $(echo #)\nls\n", [("echo $(echo #)", "\n"), ("ls", "\n")]),
    ("echo $(printf \\ #foo)\ncat AGENTS.md\n", [("echo $(printf \\ #foo)", "\n"), ("cat AGENTS.md", "\n")]),
    ("echo $(echo `echo hi # note`)\ncat AGENTS.md\n", [("echo $(echo `echo hi # note`)", "\n"), ("cat AGENTS.md", "\n")]),
    ("echo `echo $(echo 1 # a` b\n)`\nls\n", [("echo `echo $(echo 1 # a` b\n)`", "\n"), ("ls", "\n")]),
    ("echo `echo hi # \\` note\n`\ncat AGENTS.md\n", [("echo `echo hi # \\` note\n`", "\n"), ("cat AGENTS.md", "\n")]),
    ("echo `echo hi # \\\\` ; ls\n", [("echo `echo hi # \\\\`", ";"), ("ls", "\n")]),
    ("echo `# it's\n`\ncat AGENTS.md\n", [("echo `# it's\n`", "\n"), ("cat AGENTS.md", "\n")]),
    ("echo $(echo `# it's\n`)\ncat AGENTS.md\n", [("echo $(echo `# it's\n`)", "\n"), ("cat AGENTS.md", "\n")]),
    ("echo $(echo `a`#x)\nls\n", [("echo $(echo `a`#x)", "\n"), ("ls", "\n")]),
    ("echo $(echo 1 \\\n# it's\n)\nls\n", [("echo $(echo 1 # it's\n)", "\n"), ("ls", "\n")]),
])
def test_a_comment_inside_a_substitution_runs_to_the_end_of_its_line(command, parts):
    assert split_commands(command) == parts


@pytest.mark.parametrize("command, files", [
    ("echo $(printf ' # hi') > out.txt", ["out.txt"]),
    ('echo $(printf " # hi") > out.txt', ["out.txt"]),
    ("echo $(printf \\ # hi) > out.txt", ["out.txt"]),
    ("echo $(printf $'a\\' # hi') > out.txt", ["out.txt"]),
    ("echo \\$'a\\' $(echo b > inner.txt) > out.txt", ["out.txt"]),
    ("echo $(echo `echo hi # note`) > out.txt", ["out.txt"]),
    ("echo $(printf \"it's # x\") > out.txt", ["out.txt"]),
    ("echo $(echo $'a'#b) > out.txt", ["out.txt"]),
    ("echo $(echo 1 \\\n# ignored ) ( > decoy.txt\n) > out.txt", ["out.txt"]),
    ("echo $(echo `# it's\n`) > out.txt", ["out.txt"]),
    ("echo $(echo `echo $(echo 1 # ignored ( ` ) > decoy.txt\n)`) > out.txt", ["out.txt"]),
])
def test_a_quoted_or_escaped_hash_in_a_substitution_hides_no_redirect(command, files):
    assert written_files(command) == files


@pytest.mark.parametrize("command, cleaned", [
    ("echo $(echo # a )\n) > out.txt", "echo $(echo # a )\n) > out.txt"),
    ("echo $(echo a#b) > out.txt", "echo $(echo a#b) > out.txt"),
    ("echo $(printf \\)) > out.txt", "echo $(printf \\)) > out.txt"),
    ("echo $(printf $'\\')') > out.txt", "echo $(printf $'\\')') > out.txt"),
    ("make) 2>&1 | tail -5", "make 2>&1 | tail -5"),
    ("echo a#b) > out.txt", "echo a#b > out.txt"),
    ("echo $x) > out.txt", "echo $x > out.txt"),
    ("echo $() x)", "echo $() x"),
    ("echo $(echo # a )\n)) > out.txt", "echo $(echo # a )\n) > out.txt"),
    ("echo $(echo a #b) c)", "echo $(echo a #b) c)"),
])
def test_clean_keeps_the_paren_that_closes_a_substitution_and_drops_an_unopened_one(command, cleaned):
    """#1394: ``_drop_unopened`` paired the ``)`` of a comment inside ``$(...)`` with the ``(`` of ``$(`` and dropped the real closer."""
    assert shell.clean(command) == cleaned


@pytest.mark.parametrize("command", [
    "echo $(echo # a )\n) > out.txt",
    "echo $(printf \\)) > out.txt",
    "echo $(printf $'\\')') > out.txt",
])
def test_a_comment_paren_in_a_substitution_hides_no_redirect_from_written_files(command):
    """#1394: ``written_files`` lost the redirect after the substitution."""
    assert written_files(command) == ["out.txt"]


def test_masking_and_parentheses_read_a_comment_inside_a_substitution_whole():
    command = "echo $(echo 1 # a) b\n) c"
    assert shell._mask(command) == "echo SUBST c"
    assert shell.parens(command) == (0, 0)


@pytest.mark.parametrize("command, parts", [
    ("printf $'don\\'t'\nrm g\n", [("printf $'don\\'t'", "\n"), ("rm g", "\n")]),
    ("printf $'a\\\\'\nrm g\n", [("printf $'a\\\\'", "\n"), ("rm g", "\n")]),
    ("echo $(printf $'it\\'s')\nrm g\n", [("echo $(printf $'it\\'s')", "\n"), ("rm g", "\n")]),
    ("echo \"$'\"\nrm g\n", [("echo \"$'\"", "\n"), ("rm g", "\n")]),
    ("printf $'abc\nrm g\n", [("printf $'abc\nrm g", "")]),
])
def test_an_ansi_c_string_is_read_to_its_unescaped_apostrophe(command, parts):
    assert split_commands(command) == parts


def test_masking_and_parentheses_read_an_ansi_c_string_whole():
    assert shell._mask("printf $'a\\'' $(echo b)") == "printf $'a\\'' SUBST"
    assert shell.parens("(printf $'\\')'") == (1, 0)
    assert shell.parens("echo $x (cd a") == (1, 0)
    assert shell.parens("printf $'a' (cd b") == (1, 0)


@pytest.mark.parametrize("command, masked", [
    ("echo $(echo b", "echo SUBST"),
    ("echo $(echo # a", "echo SUBST"),
    ("echo $(printf '\\' # x)\n) > out.txt", "echo SUBST > out.txt"),
    ("echo $(echo $x 'a' # b)\n) > out.txt", "echo SUBST > out.txt"),
    ("echo $(echo # a` )\n) > out.txt", "echo SUBST > out.txt"),
    ("echo $(echo `a # n` # c` )\n) > out.txt", "echo SUBST > out.txt"),
    ("echo $(echo 1 \\\n# ignored ) ( > decoy.txt\n) > out.txt", "echo SUBST > out.txt"),
    ("echo $(echo `# a ) \n`) > out.txt", "echo SUBST > out.txt"),
    ("echo $(echo `x # \\` )\n`) > out.txt", "echo SUBST > out.txt"),
    ("echo $(echo `a`#x ) > out.txt", "echo SUBST > out.txt"),
    ("echo $(echo `a` # b` )\n) > out.txt", "echo SUBST > out.txt"),
    ("echo $(echo `echo $(echo 1 # ignored ( ` ) > decoy.txt\n)`) > out.txt", "echo SUBST > out.txt"),
    ("a\\ b $(c)", "a\\ b SUBST"),
    ("echo \\$'a\\' $(echo b)", "echo \\$'a\\' SUBST"),
])
def test_masking_ends_a_substitution_at_its_end_and_keeps_an_escaped_pair(command, masked):
    assert shell._mask(command) == masked


@pytest.mark.parametrize("command, masked", [
    ("echo $(printf ')') > out.txt", "echo SUBST > out.txt"),
    ('echo $(printf ")") > out.txt', "echo SUBST > out.txt"),
    ("echo $(printf '(') > out.txt", "echo SUBST > out.txt"),
    ("echo $(printf \\)) > out.txt", "echo SUBST > out.txt"),
    ("echo $(printf $'\\')') > out.txt", "echo SUBST > out.txt"),
    ("echo $(printf '\\') > out.txt", "echo SUBST > out.txt"),
    ('echo "$(printf \')\')" > out.txt', 'echo "$(printf \')\')" > out.txt'),
])
def test_a_parenthesis_in_quotes_or_escaped_does_not_end_a_substitution(command, masked):
    """#1393: the depth counted every ``(`` and ``)``, quoted or not."""
    assert shell._mask(command) == masked
    assert shell.tokens(command)[-2:] == [">", "out.txt"]


@pytest.mark.parametrize("command", [
    'echo $(echo "$(printf ")"; echo "a;b")") > out.txt && rm y',
    'echo $(echo "a $(echo ")") b") > out.txt && rm y',
])
def test_a_substitution_in_a_string_in_a_substitution_keeps_its_own_quotes(command):
    """The quotes of a ``$(`` inside a string end with it: its ``)`` and ``;`` are neither the outer closer nor a separator."""
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"
    assert shell.split_commands(command)[0][1] == "&&"
    assert shell.parens(command) == (0, 0)
    assert written_files(command) == ["out.txt"]


def test_a_quoted_parenthesis_in_a_substitution_hides_no_redirect():
    """#1393: the redirect after ``$(printf ')')`` is found."""
    assert written_files("echo $(printf ')') > out.txt") == ["out.txt"]
    assert written_files('echo "$(printf \')\')" > out.txt') == ["out.txt"]


@pytest.mark.parametrize("command, words", [
    ("printf $'don\\'t' $(echo a b)", ["printf", "$'don\\'t'", "SUBST"]),
    ("printf $'don\\'t' | tee out.txt", ["printf", "$'don\\'t'", "|", "tee", "out.txt"]),
    ("printf $'a b' > out.txt", ["printf", "$'a b'", ">", "out.txt"]),
    ("printf $'a\\'b' $'c\\'d' > out.txt", ["printf", "$'a\\'b'", "$'c\\'d'", ">", "out.txt"]),
    ("printf x$'a\\'b'y 0 > out.txt", ["printf", "x$'a\\'b'y", "0", ">", "out.txt"]),
    ("printf $'a\\\\' $'b' >> out.txt", ["printf", "$'a\\\\'", "$'b'", ">>", "out.txt"]),
    ("printf \"$'a b\" 'c d'", ["printf", "$'a b", "c d"]),
    ("echo \ue0007\ue001 $'a'", ["echo", "\ue0007\ue001", "$'a'"]),
    ("echo \ue0000\ue001 $'a'", ["echo", "\ue0000\ue001", "$'a'"]),
    ("echo $'a b' 'unbalanced", ["echo", "$'a b'", "'unbalanced"]),
    ("echo $'a\\'b' $(c d) 'x", ["echo", "$'a\\'b'", "SUBST", "'x"]),
])
def test_tokens_read_an_ansi_c_string_as_one_word_with_its_text(command, words):
    """#1376: shlex has no ANSI-C quoting, so the escaped apostrophe left a quote open and ``tokens`` fell back to ``str.split``."""
    assert shell.tokens(command) == words


def test_a_substitution_in_a_parameter_expansion_in_a_string_is_read_whole():
    """The `}` inside ``$(printf })`` in ``${v:-...}`` is the substitution's, so the words after it are kept."""
    assert split_commands('echo "$(echo ${v:-$(printf })})" b; echo c') == [
        ('echo "$(echo ${v:-$(printf })})" b', ";"), ("echo c", "")]
    assert written_files('echo "$(echo ${v:-$(printf })})" b > out.txt') == ["out.txt"]


@pytest.mark.parametrize("mark", [chr(0xE000), chr(0xE001), chr(0xE002)])
def test_tokens_leave_a_word_shaped_like_a_placeholder_alone(mark):
    """Review of #1450: a word the segment already holds in the placeholder's shape is not rewritten into a held string."""
    word = f"{mark}0{mark}"
    assert shell.tokens(f"echo {word} $'a b'") == ["echo", word, "$'a b'"]


def test_tokens_and_written_files_survive_a_segment_holding_every_private_use_character_of_the_old_search():
    """Review of #1450: the placeholder mark is a private-use character the segment lacks, so a segment holding all of U+E000..U+F8FE still reads."""
    held = "".join(map(chr, range(0xE000, 0xF8FF)))
    command = f"printf '%s' '{held}' $'a b' > out.txt"
    assert shell.tokens(command) == ["printf", "%s", held, "$'a b'", ">", "out.txt"]
    assert written_files(command) == ["out.txt"]


def test_tokens_find_a_mark_when_the_segment_holds_the_whole_private_use_block():
    """Review of #1450: with every character of U+E000..U+F8FF in the segment the mark came from beyond the block, not a character the segment holds, so a filename shaped like a placeholder stays a filename."""
    held = "".join(map(chr, range(0xE000, 0xF900)))
    command = f"echo '{held}' $'a b' > \ue0000\ue000"
    assert shell.tokens(command) == ["echo", held, "$'a b'", ">", "\ue0000\ue000"]
    assert written_files(command) == ["\ue0000\ue000"]


@pytest.mark.parametrize("command", [
    "echo $(case x in esac) > out.txt && rm y",
    "echo $(case x in\nesac\n) > out.txt && rm y",
    "echo $(case x in   esac) > out.txt && rm y",
    "echo $(case x in x) echo $(case y in esac);; esac) > out.txt && rm y",
])
def test_an_empty_case_ends_at_its_esac(command):
    """Review of #1450: ``case x in esac`` has no arm, so its ``esac`` closes the block and the ``)`` after it ends the substitution."""
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"
    assert [seg for seg, _ in split_commands(command)] == [command.split(" && ")[0], "rm y"]
    assert shell.parens(command) == (0, 0)


@pytest.mark.parametrize("command", [
    "echo $(case in in esac) > out.txt && rm y",
    "echo $(case in in in) echo a;; esac) > out.txt && rm y",
    "echo $(case in\\\n in esac) > out.txt && rm y",
    "echo $(case \"in\" in esac) > out.txt && rm y",
    "echo $(case $(echo in) in esac) > out.txt && rm y",
    "echo $(case x in x) case in in esac;; esac) > out.txt && rm y",
])
def test_a_case_subject_named_in_is_not_the_header_in(command):
    """Review of #1450: the first word after ``case`` is its subject, also when it reads ``in``; the next ``in`` opens the patterns."""
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"
    assert written_files(command) == ["out.txt"]
    assert shell.parens(command) == (0, 0)


@pytest.mark.parametrize("command", [
    "echo $(case \"x\"in in esac) > out.txt && rm y",
    "echo $(case $x\"in\" in esac) > out.txt && rm y",
    "echo $(echo `printf x` case x in x) > out.txt && rm y",
    "echo $(echo `printf x`case x in x) > out.txt && rm y",
])
def test_a_glued_word_and_a_closing_backtick_are_no_case_syntax(command):
    """Review of #1450: the subject ``"x"in`` is one word, so the next ``in`` opens the patterns; the backtick that closes a substitution leaves the command position."""
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"
    assert written_files(command) == ["out.txt"]
    assert shell.parens(command) == (0, 0)


@pytest.mark.parametrize("command", [
    "echo $(case $(printf x)in in esac) > out.txt && rm y",
    "echo $(case $((1+2))in in esac) > out.txt && rm y",
])
def test_a_word_glued_to_a_substitution_closer_continues_it(command):
    """Review of #1450: the `in` after the `)` that closes a `$(` or `$((` is the rest of the subject word, so the next `in` opens the patterns."""
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"
    assert [seg for seg, _ in split_commands(command)] == [command.split(" && ")[0], "rm y"]
    assert written_files(command) == ["out.txt"]
    assert shell.parens(command) == (0, 0)


@pytest.mark.parametrize("command", [
    "echo $(case x in `case y in y) echo x;; esac`) echo hit;; esac) > out.txt && rm y",
    "echo $(case x in x) echo `case y in y) echo x;; esac`;; esac) > out.txt && rm y",
    "echo $(case x in `case y in esac`) echo hit;; esac) > out.txt && rm y",
])
def test_a_case_inside_a_backtick_substitution_leaves_the_outer_block_alone(command):
    """Review of #1450: the inner `case` of a backtick substitution has its own patterns and `esac`; the outer block's state is as it was after the closing backtick."""
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"
    assert [seg for seg, _ in split_commands(command)] == [command.split(" && ")[0], "rm y"]
    assert written_files(command) == ["out.txt"]
    assert shell.parens(command) == (0, 0)


@pytest.mark.parametrize("command", [
    "echo $(case x in x) : ;& a|esac) echo inner;; esac) > out.txt && rm y",
    "echo $(case x in x) : ;;& a|esac) echo inner;; esac) > out.txt && rm y",
    "echo $(case `printf x` in esac) > out.txt && rm y",
    "echo $( [[ `case x in x) printf x;; esac` == x ]] ) > out.txt && rm y",
    "echo $(( `case x in x) printf 1;; esac` + 1 )) > out.txt && rm y",
])
def test_a_fall_through_arm_a_backtick_subject_and_a_case_in_backticks_inside_a_test_are_read_as_case_syntax(command):
    """Review of #1450: ``;&`` ends an arm as ``;;`` does, a backtick subject is consumed, and a ``case`` in backticks inside ``[[ ... ]]`` or ``$(( ... ))`` is a command, not an operand."""
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"
    assert [seg for seg, _ in split_commands(command)] == [command.split(" && ")[0], "rm y"]
    assert written_files(command) == ["out.txt"]
    assert shell.parens(command) == (0, 0)


@pytest.mark.parametrize("command", [
    "echo $(case x in a|esac) echo inner;; esac) > out.txt && rm y",
    "echo $(case x in (a|esac) echo inner;; esac) > out.txt && rm y",
    "echo $(case x in 'esac') echo inner;; esac) > out.txt && rm y",
    "echo $(case x in 'a'esac) echo inner;; esac) > out.txt && rm y",
    "echo $(case x in \"a\"esac) echo inner;; esac) > out.txt && rm y",
    "echo $(case x in x) for i in esac; do echo $i; done;; y) echo b;; esac) > out.txt && rm y",
])
def test_a_pattern_esac_after_in_still_opens_no_end(command):
    """Review of #1450: only the bare first word after ``in`` is the closing ``esac``; one in a pattern list or quoted is a pattern."""
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"


@pytest.mark.parametrize("command", [
    "echo $(time -p case x in x) echo a;; esac) > out.txt && rm y",
    "echo $(time case x in x) echo a;; esac) > out.txt && rm y",
    "echo $(time -p time -p case x in x) echo a;; esac) > out.txt && rm y",
])
def test_time_p_keeps_the_command_position_for_a_case(command):
    """Review of #1450: ``-p`` of the ``time`` prefix leaves the next word a command word, so ``case`` opens a block and its pattern's ``)`` ends nothing."""
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"
    assert [seg for seg, _ in split_commands(command)] == [command.split(" && ")[0], "rm y"]
    assert written_files(command) == ["out.txt"]


@pytest.mark.parametrize(("command", "files"), [
    ("echo hi > \ue000''\ue0000\ue000''\ue000", ["\ue000\ue0000\ue000\ue000"]),
    ("echo $'a' > \ue000''\ue0000\ue000''\ue000", ["\ue000\ue0000\ue000\ue000"]),
])
def test_quote_removal_cannot_make_a_placeholder_of_a_filename(command, files):
    """Review of #1450: empty quotes between private-use characters joined the placeholder's shape after shlex, so a held string replaced the filename or its index raised."""
    assert written_files(command) == files
    assert shell.tokens(command)[-1] == files[0]


@pytest.mark.parametrize("command", [
    "echo $( [[ ( case == case ) ]]; echo inner) > out.txt",
    "echo $( [[ ( a ) && ( ( case ) ) ]]; echo inner) > out.txt",
    "echo $( [[ ( a ) ]] && case x in x) echo a;; esac; echo inner) > out.txt",
    "echo $( [[ ( $(case x in x) echo a;; esac) ) ]]; echo inner) > out.txt",
])
def test_a_grouping_paren_in_a_conditional_keeps_case_an_operand(command):
    """Review of #1450: the ``(`` of ``[[ ( ... ) ]]`` is grouping, not a nested ``$(``, so ``case`` inside it opens no block."""
    assert shell._mask(command) == "echo SUBST > out.txt"
    assert written_files(command) == ["out.txt"]


@pytest.mark.parametrize("command", [
    "echo $(case x in $(case y in y) echo x;; esac)) echo hit;; esac) > out.txt",
    "echo $(case x in ($(case y in y) echo x;; esac)) echo hit;; esac) > out.txt",
    "echo $(case x in a|$(case y in y) echo x;; esac)) echo hit;; esac) > out.txt",
])
def test_a_case_in_a_substitution_in_a_pattern_opens_a_block(command):
    """Review of #1450: a ``$(`` inside a ``case`` pattern is a nested substitution, not the optional ``(`` before a pattern, so its own ``case`` opens a block."""
    assert shell._mask(command) == "echo SUBST > out.txt"
    assert written_files(command) == ["out.txt"]
    assert shell.segments(command) == [command]


def test_a_closing_bracket_pair_with_no_conditional_open_is_a_plain_word():
    """A ``]]`` argument closes no ``[[``: the ``case`` after it still opens a block, and the substitution ends at its own ``)``."""
    command = "echo $(echo ]] ; case x in x) echo a;; esac) > out.txt"
    assert shell._mask(command) == "echo SUBST > out.txt"
    assert written_files(command) == ["out.txt"]


@pytest.mark.parametrize("command", [
    "echo $( [[ x == ]]$suffix && case == case ]]; echo inner) > out.txt && rm y",
    "echo $( [[ x == ]]\"a\" && case == case ]]; echo inner) > out.txt && rm y",
    "echo $( [[ x == ]]\\x && case == case ]]; echo inner) > out.txt && rm y",
    "echo $( [[ x == ]]`echo` && case == case ]]; echo inner) > out.txt && rm y",
    "echo $( [[ x == ]]#c && case == case ]]; echo inner) > out.txt && rm y",
])
def test_review_of_1450_a_closing_bracket_pair_that_goes_on_as_a_word_closes_no_conditional(command):
    """Review of #1450: ``]]$suffix`` is one word, the right-hand side of ``==``, so the ``case`` operands after it open no block."""
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"
    assert written_files(command) == ["out.txt"]
    assert [sep for _, sep in split_commands(command)] == ["&&", ""]
    assert shell.parens(command) == (0, 0)


@pytest.mark.parametrize("command", [
    "echo $(f() { case x in x) echo a;; esac; }; f) > out.txt && rm y",
    "echo $(f ( ) { case x in x) echo a;; esac; }; f) > out.txt && rm y",
    "echo $(function f { case x in x) echo a;; esac; }; f) > out.txt && rm y",
    "echo $(function f() { case x in x) echo a;; esac; }; f) > out.txt && rm y",
])
def test_review_of_1450_a_case_in_a_function_body_opens_a_block(command):
    """Review of #1450: the brace that opens a function body is at a command position, so the ``case`` in it opens a block whose pattern ``)`` is no closer."""
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"
    assert written_files(command) == ["out.txt"]
    assert [sep for _, sep in split_commands(command)] == ["&&", ""]
    assert shell.parens(command) == (0, 0)


@pytest.mark.parametrize("command", [
    "echo $(function f case x in x) :;; esac) > out.txt && rm y",
    "echo $(function f if :; then case x in x) :;; esac; fi) > out.txt && rm y",
])
def test_review_of_1450_a_compound_command_body_without_a_brace_is_at_a_command_position(command):
    """Review of #1450: ``function f case x in x) ...`` has the ``case`` as its body, so its pattern ``)`` is no closer."""
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"
    assert written_files(command) == ["out.txt"]
    assert [sep for _, sep in split_commands(command)] == ["&&", ""]
    assert shell.parens(command) == (0, 0)


@pytest.mark.parametrize("command", [
    "echo $(case x in x) echo <(printf x) case ignored;; esac) > out.txt && rm y",
    "echo $(case x in x) echo >(cat) case ignored;; esac) > out.txt && rm y",
])
def test_review_of_1450_a_process_substitution_in_an_arm_leaves_its_arguments_arguments(command):
    """Review of #1450: the ``)`` of ``<(...)`` is no pattern's, so the ``case`` after it is an argument and opens no block."""
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"
    assert written_files(command) == ["out.txt"]
    assert [sep for _, sep in split_commands(command)] == ["&&", ""]
    assert shell.parens(command) == (0, 0)


def test_the_empty_parentheses_of_a_substitution_start_no_command_word():
    """``$()`` is a word, not a function definition: the ``case`` after it is an argument, and the ``)`` after ``x`` closes the substitution."""
    command = "echo $(echo $() case x) > out.txt && rm y"
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"
    assert written_files(command) == ["out.txt"]


def test_a_brace_that_is_no_function_body_opens_no_command_position():
    """Only the brace after ``function name`` starts a body: in ``echo function f {`` it is an argument, so the ``case`` after it is one too."""
    command = "echo $(echo function f { case x) > out.txt && rm y"
    assert shell._mask(command) == "echo SUBST > out.txt && rm y"
    assert written_files(command) == ["out.txt"]


def test_a_shell_write_is_an_edit_for_edit_matchers_only():
    ev = _events("Bash", {"command": "sed -i s/a/b/ f"})[0]
    assert Matcher(tools=("Edit",))(ev) and not Matcher(tools=("Read",))(ev)
    assert not Matcher(tools=("Edit",))(_events("Bash", {"command": "pytest > test.log"})[0])


def test_wrapper_programs_are_found():
    assert program("timeout 300 uv run python -m pytest") == "pytest"
    assert program("FOO=1 nice -n 10 nohup make") == "make"


def _trace(*calls, result=True, is_error=False):
    lines = []
    for i, (tool, args, failed) in enumerate(calls):
        lines.append({"type": "assistant", "message": {"id": f"m{i}", "content": [
            {"type": "tool_use", "id": f"t{i}", "name": tool, "input": args}]}})
        lines.append({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"t{i}", "content": "x", "is_error": failed}]}})
    if result:
        lines.append({"type": "result", "subtype": "success", "is_error": is_error, "num_turns": len(calls)})
    return "\n".join(json.dumps(x) for x in lines)


LAST_OK = parse_contract({"actions": {"test": {"tool": "Bash", "command": "pytest"}}, "rules": [{"last_ok": "test"}]})


@pytest.mark.parametrize("command, hidden", [
    ("pytest -q; echo done", True), ("pytest -q || true", True), ("pytest -q\ngit status", True),
    ("pytest -q & echo done", True), ("pytest -q && git status", False), ("pytest -q", False),
    ("pytest -q | tail -5", True), ("set -e; pytest -q; echo done", False),
    ("set -e; pytest -q || true", True), ("for f in a b; do pytest $f; done", True),
    ("pytest -q &", True), ("while read f; do pytest $f; done < list", True),
    ("for f in a b; do pytest $f; done && git diff", True),
    ("set -e; for f in a b; do pytest $f; done", False),
    ("if x; then for f in a b; do pytest $f; done; fi", True), ("seq 3 | while read f; do pytest $f; done", True),
    ("{ for f in a b; do pytest $f; done; }", True),
    ('grep -nE "for|while" x.py && pytest -q', False), ('git commit -m "do for later" && pytest -q', False),
    ("files=$(for f in a; do echo $f; done); pytest -q", False),
    ("pytest -q && echo PASS || echo FAIL", True), ("pytest -q && git diff; echo done", True),
    ("pytest -q && echo ok &", True), ("set -e; pytest -q && echo ok; echo end", True),
    ("cd x && pytest -q && git status", False), ("set -e; cd x && pytest -q; echo end", False),
    ("{ pytest -q && echo ok; }", False),
    # `set -e` / `pipefail` count from where they are set, and only as a `set` command
    ("cat > ci.sh <<'EOF'\nset -euo pipefail\nEOF\npytest -q | tail -5", True),
    ("cat > ci.sh <<'EOF'\nset -e\nEOF\npytest -q; echo done", True),
    ("pytest -q; set -e; echo done", True), ("# set -o pipefail\npytest -q | tail -5", True),
    ("echo 'set -e'; pytest -q; echo done", True), ("grep -r pipefail .; pytest -q | tail -5", True),
    ("grep -e foo x; pytest -q; echo done", True), ("grep -o pipefail x; pytest -q | tail -5", True),
    ("set -euo pipefail; pytest -q | tail -5; echo done", False), ("set -o errexit; pytest -q; echo done", False),
    ("set -e; set +e; pytest -q; echo done", True), ("set -o pipefail; set +o pipefail; pytest -q | tail -5", True),
    # a trailing `&` backgrounds the whole list or group it ends, and nothing before it
    ("{ pytest -q; } &", True), ("if x; then pytest -q; fi &", True), ("make && { pytest -q; } &", True),
    ("(cd sub; pytest -q) &", True), ("{ pytest -q && git diff; }; echo done", True),
    ('set -e; { pytest -q; echo ")"; } &', True), (r"set -e; { pytest -q; echo \); } &", True),
    ('set -e; (pytest -q; echo "\\"(") &', True),
    # a `set` inside `( ... )` ends with the subshell; inside `{ ... }` it stays
    ("(set -e; make); pytest -q; echo done", True), ("(set -e); pytest -q; echo done", True),
    ("(set -o pipefail); pytest -q | tail -5", True), ("(set -e; pytest -q); echo done", True),
    ("(set -e; pytest -q; make)", False), ("(set -o pipefail; pytest -q | tail -5)", False),
    ('(set -e; echo "("); pytest -q; echo done', True), ("while x; do (set -e; pytest -q); done", True),
    ("{ set -e; }; pytest -q; echo done", False),
])
def test_a_later_command_hides_the_status_of_an_earlier_one(command, hidden):
    for grain in ("split", "call"):
        run = parse_run(_trace(("Bash", {"command": command}, False)), grain=grain)
        assert (check_contract(run, LAST_OK) != []) is hidden, (command, grain)


def test_a_chained_call_is_one_call():
    run = parse_run(_trace(("Bash", {"command": "cd x && make && make test && git diff"}, True),
                           ("Read", {"file_path": "/w/a"}, False)))
    assert len(run.events) == 3 + 1 and run.calls() == 2 and run.failed_calls() == 1
    path = profile([run, run])["path"]
    assert path["tool_calls_mean"] == 2 and path["failed_calls_mean"] == 1


def test_a_run_that_made_calls_but_wrote_no_result_failed():
    died = parse_run(_trace(("Read", {"file_path": "/w/a"}, False), result=False))
    done = parse_run(_trace(("Read", {"file_path": "/w/a"}, False)))
    assert died.passed is False and done.passed is True
    rep = profile([done, died, died, died])["result"]
    assert (rep["judged"], rep["passed"], rep["success_rate"]) == (4, 1, 0.25)
    assert parse_run("").passed is None  # nothing happened: nothing to judge


@pytest.mark.parametrize("contract, needle", [
    ({"actions": {"a": {"tool": "Bash"}}, "rules": [{"requires": 5}]}, "requires"),
    ({"actions": {"a": {"tool": "Bash"}}, "rules": [{"requires": [["a"]]}]}, "requires"),
    ({"actions": {"a": {"tool": "Bash"}}, "rules": [{"requires": {"a": 1}}]}, "requires"),
    ({"actions": {"a": {"tool": 5}}, "rules": []}, "tool"),
    ({"actions": {"a": {"tool": [["Bash"]]}}, "rules": []}, "tool"),
])
def test_a_malformed_rule_argument_or_tool_is_a_value_error(contract, needle):
    with pytest.raises(ValueError, match=needle):
        parse_contract(contract)


def test_load_outcomes_wants_booleans(tmp_path):
    o = tmp_path / "o.json"
    o.write_text('{"a": 1}')
    with pytest.raises(ValueError, match="true/false"):
        load_outcomes(o)


def test_an_outcome_key_may_be_a_stem():
    runs = [parse_run("", "dir/run1.jsonl"), parse_run("", "dir/run2.jsonl")]
    assert apply_outcomes(runs, {"run1": True, "run2": False}) == []
    assert [r.passed for r in runs] == [True, False]


def test_a_deeply_nested_trace_line_is_skipped_not_fatal():
    raw = "[" * 200000 + "\n" + _trace(("Read", {"file_path": "/w/a"}, False))
    assert [e.kind for e in parse_run(raw).events] == ["Read"]


def test_repeated_steps_collapse_into_one_strategy_shape():
    a = parse_run(_trace(*[("Read", {"file_path": "/w/a"}, False)] * 3, ("Edit", {"file_path": "/w/b"}, False)))
    b = parse_run(_trace(("Read", {"file_path": "/w/a"}, False), ("Edit", {"file_path": "/w/b"}, False)))
    assert a.shape() == b.shape() == ["Read", "Edit"]


def test_events_from_a_normalized_trace_split_like_a_bash_call():
    run = run_from_events([{"kind": "command", "text": "make && pytest", "rc": 1}, {"kind": "read", "path": "a"}])
    assert [e.kind for e in run.events] == ["Bash:make", "Bash:pytest", "Read"]
    assert run.calls() == 2 and run.failed_calls() == 1


@pytest.mark.parametrize("command, masked", [
    ("for f in a; do pytest $f; done; make", [("Bash:pytest", True), ("Bash:make", False)]),
    ("if x; then pytest; fi", [("Bash:x", True), ("Bash:pytest", False)]),
    ("if x; then make; pytest; fi", [("Bash:x", True), ("Bash:make", True), ("Bash:pytest", False)]),
    ("select x in a b; do pytest; done", [("Bash:pytest", True)]),
    ("until x; do pytest; done", [("Bash:x", True), ("Bash:pytest", True)]),
    ("(for f in a; do pytest; done)", [("Bash:pytest", True)]),
    ("! while read f; do pytest $f; done", [("Bash:read", True), ("Bash:pytest", True)]),
    ("if c; then :; else for f in a; do pytest; done; fi", [("Bash:c", True), ("Bash::", True), ("Bash:pytest", True)]),
    ("for a in b; do for g in c; do :; done; pytest; done", [("Bash::", True), ("Bash:pytest", True)]),
    # a trailing `&` ends at its group; the commands after it are their own
    ("{ make; } & pytest -q", [("Bash:make", True), ("Bash:pytest", False)]),
    ("if x; then make; fi & pytest -q", [("Bash:x", True), ("Bash:make", True), ("Bash:pytest", False)]),
    ("echo fi & pytest -q", [("Bash:echo", True), ("Bash:pytest", False)]),
    ("{ make; }; pytest -q", [("Bash:make", True), ("Bash:pytest", False)]),
    ("set -o errexit; make; pytest", [("Bash:make", False), ("Bash:pytest", False)]),
    ("set -ue; make; pytest", [("Bash:make", False), ("Bash:pytest", False)]),
    ("set -e\nmake\npytest", [("Bash:make", False), ("Bash:pytest", False)]),
])
def test_loop_bodies_and_errexit_set_which_status_is_masked(command, masked):
    assert [(e.kind, e.masked) for e in _events("Bash", {"command": command})] == masked


# the case header (#932) ------------------------------------------------------------------------------------------

_OLD_CASE_HEADER = re.compile(r"^(?:(?:\(++|(?:if|then|else|elif|do|while|until|!|\{)(?=\s))\s*)*case\b.*?\bin\b\s*")


@pytest.mark.parametrize("line", [
    "make", "case", "(make)", "case x in a) make", "case x in", "case $x in\n a) make", "(case x in a) make",
    "((case x in a)", "( (case x in a)", "(  ( case x in a)", "if case x in a)", "! (case x in a)", "{ case x in a)",
    "while (( case x in a)", "if (case x in a)", "(if case x in a)", "case x", "(case x", "((case x", "if case x",
    "case x in a) make ;; esac", "case x in\n", "case x\n in a)", "if if then case x in a)", "do ! { ( case x in y)",
    "( ( ( (  case a in b", "if(case x in a)", "(if(case x in a)", "ifcase x in a)", "(casex in a)", "case x inn a)",
    "x case y in a)", "))case x in a)", "(" * 16 + "case x in a)", "(" * 16 + "case x", "if " * 20 + "case x in a)",
])
def test_the_case_header_pattern_ends_where_the_old_one_did(line):
    old, new = _OLD_CASE_HEADER.match(line), shell._CASE_HEADER.match(line)
    assert (new.end() if new else None) == (old.end() if old else None)


def test_split_commands_reads_a_case_after_a_long_run_of_openers_without_an_in():
    assert shell.split_commands("(" * 1000 + "case") == [("(" * 1000 + "case", "")]


def _case_header_call(run: int) -> partial:
    return partial(shell._CASE_HEADER.match, "(" * run + "case")


def test_the_case_header_pattern_reads_a_run_of_openers_in_linear_time():
    ratio, result = growth(lambda k: partial(shell.split_commands, "(" * k + "case"), 10)
    assert ratio < GROWTH_LIMIT and result == [("(" * 160 + "case", "")]
    ratio, result = growth(lambda k: _case_header_call(k), 10)
    assert ratio < GROWTH_LIMIT and result is None
