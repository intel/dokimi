# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A run's trace graph: the ordered steps of its main thread, from ``events.jsonl``.

Every event of the normalized trace (:mod:`dokimi.repos.events`) becomes zero or more labels:

* a ``command`` is split at its unquoted ``&&``, ``||``, ``;``, ``|`` and newlines (:func:`split_script`);
  each part gets one phase label (``inspect``, ``checkout``, ``install``, ``test``, ``build``, ``run``,
  ``author``, ``inspect``, ``other``); noise (``echo``, ``cd``, ``export``, loop keywords) gets none. A
  heredoc body is not read, only its head; a pure file read (``cat``, ``sed -n``, ``head``) gets no label,
  its ``read`` event carries the step.
* a ``read`` is ``read``; an ``edit`` is ``author``;
* a ``tool`` maps by name (:data:`TOOL_LABELS`); a ``Skill`` call is ``load_skill``.

``probe`` and ``choice`` events repeat a command and add no step. Events a subagent made (``agent``) are not
the main thread's graph and are left out.

The path is the label sequence with consecutive repeats collapsed. ``hops`` is its length, ``loops`` the
number of hops that revisit a label already on the path. The shape is a comparison aid, not a verdict: the
trace gate (:mod:`dokimi.gate.trace_gate`) decides whether a shorter path kept the steps a task needs.
"""

from __future__ import annotations

import re
import shlex
from collections import Counter
from collections.abc import Iterable, Iterator
from typing import Any

from dokimi.repos.probes import command_words
from dokimi.repos.shell_redirects import without_redirects
from dokimi.repos.shell_split import close_of, split_script

NOISE = frozenset({"echo", "cd", "set", "export", "unset", "true", ":", "mkdir", "exit", "for", "while", "done",
                    "fi", "if", "printf", "shopt", "trap", "wait", "sleep", "local", "return", "break",
                    "then", "do", "else", "elif", "[", "[[", "test", "read"})  # guards and loop plumbing, no step
LEAD = re.compile(r"^(?:do|then|else|if|elif|while|until)\s+")  # a condition is a command: read what follows
# commands that look up or print a name and never run it: ``grep -rn pytest`` is no test run
INSPECT_HEADS = frozenset({"grep", "egrep", "fgrep", "rg", "which", "whereis", "type", "cat", "head", "tail", "less",
                           "more", "ls", "wc", "file", "stat", "diff", "cmp", "sort", "cut", "awk", "readlink"})
HEREDOC = re.compile(r"<<-?\s*['\"]?\w+['\"]?")
QUOTED = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'[^']*'")
DEV_NULL = re.compile(r"\d*>>?\s*/dev/null|&>\s*/dev/null|\d*>&\d+")
TEST_TOOLS = r"pytest|py\.test|ctest|unittest|tox|nox|vitest|jest|rspec"

# First match wins. Make goals are checked separately at the ``test`` phase.
PHASES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("inspect", re.compile(r"(?:^|\s)(?:--version|-V|--help)(?:\s|$)")),
    ("checkout", re.compile(r"\bgit\s+(?:clone|checkout|fetch|switch|pull|worktree)\b")),
    ("install", re.compile(r"\b(?:pip3?|uv|conda|mamba|apt(?:-get)?|npm|pnpm|yarn|brew|cargo|poetry|bundle|gem)"
                           r"\s+(?:-\S+\s+)*(?:install|add|sync|env\s+create)\b")),
    ("test", re.compile(rf"\b(?:{TEST_TOOLS}|go\s+test|cargo\s+test"
                        r"|bazel\s+test|(?:npm|yarn|pnpm)\s+(?:run\s+)?test|mvn\s+test|gradle\s+test"
                        r"|python3?\s+-m\s+(?:pytest|unittest))\b")),
    ("build", re.compile(r"\b(?:make|cmake|ninja|bazel\s+build|go\s+build|cargo\s+build|mvn|gradle|tsc|gcc|g\+\+"
                         r"|clang\+*|meson|configure|python3?\s+-m\s+build|npm\s+run\s+build)\b")),
    ("run", re.compile(r"(?:^|\s)(?:python3?|node|java|ruby|perl)\s|(?:^|\s)(?:bash|sh)\s+[^-\s]|(?:^|\s)\./\S")),
    ("author", re.compile(r"\d*>{1,2}(?!&)|\btee\b|\bsed\s+-i|\bpatch\b|\bgit\s+apply\b|\bcp\b|\bmv\b|\btouch\b"
                          r"|\bchmod\b|\brm\b")),
    ("inspect", re.compile(r"\b(?:git\s+(?:status|log|diff|show|blame|branch|ls-files)|ls|find|grep|rg|wc|file|stat"
                           r"|tree|which|nproc|uname|env|pwd|lscpu|readlink|diff|cmp|id)\b")),
)
READ_ONLY = re.compile(r"^\s*(?:cat|head|tail|nl|less|more)\b|^\s*sed(?:\s+-[A-Za-z]+)*?\s+-[A-Za-z]*n\b")
# a read command that writes is not a pure read: a redirect (checked with quotes masked)
REDIRECT = re.compile(r"\d*>{1,2}(?!&)")
# a sed ``w`` command: at the start, after ``;``, ``{``, ``}``, or right after an address or s flags
SED_W_CMD = re.compile(r"(?:^|[;{}!]|[/\d$])[gpiImMe\d]*w(?:\s|$)")
# a sed command behind a wrapper (``xargs -0 sed``, ``/usr/bin/sed``): the word where sed starts
SED_WORD = re.compile(r"(?:^|\s)(?:\S*/)?sed(?=\s|$)")
SED_WRAPPERS = frozenset({"xargs", "sudo", "env", "nice", "nohup", "time", "command"})
# stages of a pipeline that do real work; a tee after one of them logs it and adds nothing
PIPE_WORK = frozenset({"checkout", "install", "test", "build", "run"})
TEE = re.compile(r"^[\s&(]*(?:sudo\s+)?tee\b")  # ``|&`` leaves ``&`` at the start of the stage

TOOL_LABELS: dict[str, str] = {
    "skill": "load_skill",
    "read": "read", "view": "read", "readfile": "read", "read_file": "read", "notebookread": "read",
    "grep": "search", "glob": "search", "ls": "search", "rg": "search", "search": "search", "find": "search",
    "write": "author", "edit": "author", "multiedit": "author", "multi_edit": "author",
    "str_replace_editor": "author", "str_replace": "author", "create": "author", "notebookedit": "author",
}


def _sed_args(tokens: list[str]) -> tuple[bool, list[str]]:
    """The in-place flag and the scripts of a split sed command (``tokens[0]`` is sed)."""
    scripts: list[str] = []
    inplace = False
    has_script = False
    i = 1
    while i < len(tokens):
        t = tokens[i]
        i += 1
        if t.startswith("--expression="):
            scripts.append(t.split("=", 1)[1])
            has_script = True
        elif t == "--expression":
            scripts.append(tokens[i] if i < len(tokens) else "")
            has_script = True
            i += 1
        elif t.startswith("--in-place"):
            inplace = True
        elif t.startswith("--"):
            continue
        elif t.startswith("-") and len(t) > 1:  # a cluster such as -ni or -ie
            flags = t[1:]
            inplace = inplace or "i" in flags
            if "e" in flags:  # the script is the next word
                scripts.append(tokens[i] if i < len(tokens) else "")
                has_script = True
                i += 1
            elif "f" in flags:  # the script file is the next word; its text is not read
                has_script = True
                i += 1
        elif not has_script:
            scripts.append(t)
            has_script = True
    return inplace, scripts


def sed_writes(command: str) -> bool:
    """Whether a sed command writes: ``-i`` (in place), or a ``w`` command in a script it runs.

    The command is split with shell quoting, so a quoted ``-i`` or ``w`` in a file name or an address is not
    read as a flag or a command. The first word that is not an option is the script, unless ``-e`` gives one.
    """
    try:
        tokens = shlex.split(command)
    except ValueError:
        return False  # unbalanced quotes: not a command this can read
    inplace, scripts = _sed_args(tokens)
    return inplace or any(SED_W_CMD.search(s) for s in scripts)


_MAKE_VALUE_OPTIONS = frozenset({
    "--directory", "--file", "--makefile", "--include-dir", "--old-file", "--assume-old",
    "--new-file", "--assume-new", "--what-if", "--eval",
})
_MAKE_TEST_GOAL = re.compile(rf"^(?:check|test)\b|\b(?:{TEST_TOOLS})\b")
_MAKE_WORD = re.compile(r"\bmake(?=\s)")


def _make_test(command: str, scan: str) -> bool | None:
    """Whether make runs tests, or None to leave classification to the other patterns."""
    if "make" not in command:
        return None
    try:
        words = shlex.split(without_redirects(command))
    except ValueError:
        words = []  # fall back to the quote-masked heuristic for Bash quoting shlex cannot read
    for program, *args in command_words(words):
        if program == "make":
            return any(_is_make_test_goal(goal) for goal in _make_goals(args))
    # Keep matching make behind an opaque launcher such as docker run. As before,
    # only the first goal is considered on this path, and quoted words are masked.
    if match := _MAKE_WORD.search(scan):
        goals = _make_goals(scan[match.end():].split())
        if _is_make_test_goal(next(goals, "")):
            return True
    return None


def _is_make_test_goal(word: str) -> bool:
    return "=" not in word and _MAKE_TEST_GOAL.search(word) is not None


def _short_make_option_takes_value(word: str, following: str) -> bool:
    """Whether the first value-taking option in a short cluster needs the next word."""
    for end, option in enumerate(word[1:], 2):
        if option in "CfIoWEjlO":
            if end != len(word):
                return False  # the rest of this word is its value
            return option in "CfIoWE" or (option == "j" and (
                following.isdigit() or following.startswith("$") or following in (_SUB_MARK, '""')
            ))
    return False


def _make_goals(args: list[str]) -> Iterator[str]:
    """Yield make's positional arguments while consuming option values once."""
    words = iter(enumerate(args))
    for index, word in words:
        if word == "--":
            yield from (goal for _, goal in words)
            return
        if word in _MAKE_VALUE_OPTIONS:
            next(words, None)
        elif not word.startswith("-"):
            yield word
        elif not word.startswith("--"):
            following = args[index + 1] if index + 1 < len(args) else ""
            if _short_make_option_takes_value(word, following):
                next(words, None)


def phase_of(part: str) -> str | None:
    """The phase label of one command part, or ``None`` for noise and pure reads."""
    text = LEAD.sub("", part.strip()).lstrip("({").rstrip(")}").rstrip()  # a subshell's parens are not words
    head = HEREDOC.sub(" ", text)  # the operator goes; a redirect after it stays
    while (prefix := PREFIX.match(head)):
        head = head[prefix.end():]
    words = head.split()
    if not words or words[0] in NOISE:
        return None
    unquoted = DEV_NULL.sub(" ", head)
    scan = QUOTED.sub('""', unquoted)
    if words[0] == "sed" or words[0] in SED_WRAPPERS or words[0].endswith("/sed"):
        found = SED_WORD.search(head)  # sed may sit behind a wrapper: its own words decide
        if found and sed_writes(head[found.start():].lstrip()):
            return "author"
    if READ_ONLY.match(scan):
        # a pure read is no step, whatever file it names (pytest.ini, ./src/x.py); a read that writes is an author step
        return "author" if REDIRECT.search(scan) else None
    if words[0] in INSPECT_HEADS:  # it names a tool and does not run it
        return "author" if REDIRECT.search(scan) else "inspect"  # a write after it is still an author step
    return _pattern_phase(head, scan)


def _pattern_phase(head: str, scan: str) -> str:
    """Match the phase table after the command-specific read checks."""
    for label, pattern in PHASES:
        if label == "test" and (is_make_test := _make_test(head, scan)) is not None:
            if is_make_test:
                return "test"
            continue
        if pattern.search(scan):
            return label
    return "other"


WRAPPED = re.compile(r"""^\s*(?:bash|sh|zsh)\s+-l?c\s+(?:'(?P<s>[^']*)'|"(?P<d>(?:[^"\\]|\\.)*)")\s*$""", re.S)


HEREDOC_DELIM = re.compile(r"-?[ \t]*(['\"]?)(\w+)\1")


# Line scanner: quote and ``$( )`` state carries across lines, as the shell does; ``stack`` holds
# the open frames (top, sub, bt, dq, sq, ansi, arith, paren, case).
_KEYWORD = re.compile(r"case(?=[ \t])|esac(?![\w-])")  # ``case-b`` is a pattern or a name, no keyword
_BEFORE_ESAC = re.compile(r"(?:[)}]|(?<![\w-])(?:in|fi|done|esac))$")  # ``esac`` may also follow these
# what decides a ``((``: an escape or a quoted span is skipped whole (an unclosed quote takes the rest)
_PAREN = re.compile(r"""\\.|\$'(?:[^'\\]|\\.)*'|'[^']*'|"(?:[^"\\]|\\.)*"|["'].*|[()]""")


def _nested(line: str, i: int, stack: list[str]) -> int | None:
    """Open a ``$(`` frame or close a backtick one at ``i``; the index past it, or None."""
    if line.startswith("$(", i):
        stack.append("sub")
        return i + 2
    if line[i] == "`":
        if stack[-1] == "bt":
            stack.pop()
        else:
            stack.append("bt")
        return i + 1
    return None


def _heredoc(line: str, i: int, opened: list[str]) -> int:
    """A heredoc operator at ``i``: its delimiter is queued in ``opened``; the index past the head."""
    m = HEREDOC_DELIM.match(line, i + 2)
    if m is None:
        return i + 2
    opened.append(m.group(2))
    return m.end()


def _is_subshell(line: str, j: int) -> bool:
    """Whether the ``((`` or ``$((`` whose body starts at ``j`` is a subshell: bash reads it as
    arithmetic only up to a ``))``, and a ``)`` not followed by one ends it as a subshell."""
    depth = 0
    for m in _PAREN.finditer(line, j):
        if m.group(0) == "(":
            depth += 1
        elif m.group(0) == ")":
            if depth == 0:
                return not line.startswith(")", m.end())
            depth -= 1
    return False  # no decision on this line: arithmetic, as the common case


def _arith_open(line: str, i: int, stack: list[str]) -> int | None:
    """``$((`` or ``((`` at ``i``: an arithmetic frame, or a subshell, where only the ``$(`` or the
    first ``(`` opens and the next ``(`` is a group of its own; the index past it, or None."""
    dollar = line.startswith("$((", i)
    if not (dollar or line.startswith("((", i)):
        return None
    body = i + (3 if dollar else 2)
    if not _is_subshell(line, body):
        stack.append("arith")
        return body
    if dollar:
        stack.append("sub")
        return i + 2
    stack.append("paren")
    return i + 1


def _command_position(line: str, i: int, word: str) -> bool:
    """Whether the ``case`` or ``esac`` at ``i`` is read as a keyword, not as an argument."""
    before = line[:i].rstrip(" \t")
    if not before or before[-1] in ";&|(":
        return True
    return word == "esac" and _BEFORE_ESAC.search(before) is not None


def _keyword_at(line: str, i: int, stack: list[str]) -> int | None:
    """``case`` in command position opens a frame that ``esac`` closes, so a pattern's ``)`` is no
    end of a ``$( )``; the index past the keyword, or None."""
    if i and (line[i - 1].isalnum() or line[i - 1] in "_-./$"):
        return None
    m = _KEYWORD.match(line, i)
    if m is None or not _command_position(line, i, m.group(0)):
        return None
    if m.group(0) == "case":
        stack.append("case")
    elif stack[-1] == "case":
        stack.pop()
    else:
        return None
    return m.end()


def _comment_start(line: str, i: int) -> bool:
    """A ``#`` at ``i`` starts a comment when it begins a word: not after ``\\ `` (an escaped space)."""
    if i == 0:
        return True
    if line[i - 1] not in " \t;&|()":
        return False
    return not (line[i - 1] == " " and i > 1 and line[i - 2] == "\\")


def _step_sq(line: str, i: int, stack: list[str], opened: list[str]) -> int:
    if line[i] == "'":
        stack.pop()
    return i + 1


def _step_dq(line: str, i: int, stack: list[str], opened: list[str]) -> int:
    c = line[i]
    if c == "\\":
        return i + 2
    if c == '"':
        stack.pop()
        return i + 1
    return _nested(line, i, stack) or i + 1


def _step_ansi(line: str, i: int, stack: list[str], opened: list[str]) -> int:
    """``$'...'``: a backslash escapes the next character, so ``\\'`` does not end it."""
    c = line[i]
    if c == "\\":
        return i + 2
    if c == "'":
        stack.pop()
    return i + 1


def _step_arith(line: str, i: int, stack: list[str], opened: list[str]) -> int:
    if line[i] == "\\":
        return i + 2
    if line[i] == "(":  # a group in arithmetic: its ``)`` is not the arithmetic's
        stack.append("paren")
        return i + 1
    if line.startswith("))", i):
        stack.pop()
        return i + 2
    return _nested(line, i, stack) or i + 1


def _open(line: str, i: int, stack: list[str]) -> int | None:
    """Open a quote, a ``$'`` string, a group or an arithmetic frame at ``i``; the index past it, or None."""
    if (j := _arith_open(line, i, stack)) is not None:
        return j
    c = line[i]
    if c == "'":
        stack.append("sq")
    elif c == '"':
        stack.append("dq")
    elif line.startswith("$'", i):
        stack.append("ansi")
        return i + 2
    elif c == "(":  # a subshell group: its ``)`` closes it, not an enclosing ``$(``
        stack.append("paren")
    else:
        return None
    return i + 1


def _step_code(line: str, i: int, stack: list[str], opened: list[str]) -> int:
    c = line[i]
    if c == "\\":
        return i + 2
    if c == ")" and stack[-1] in ("sub", "paren"):
        stack.pop()
        return i + 1
    if c == "#" and _comment_start(line, i):  # a comment: the rest of the line
        return len(line)
    if (j := _keyword_at(line, i, stack)) is not None:
        return j
    if (j := _open(line, i, stack)) is not None:
        return j
    if line.startswith("<<<", i):  # a herestring
        return i + 3
    if line.startswith("<<", i):
        return _heredoc(line, i, opened)
    return _nested(line, i, stack) or i + 1


_STEPS = {"sq": _step_sq, "dq": _step_dq, "arith": _step_arith, "ansi": _step_ansi}


def _carried(text: str) -> str:
    """What the next line needs of a ``text`` that ends in a continuation backslash: its last word
    character, and one blank if blanks follow it."""
    head = text[:-1]
    word = head.rstrip(" \t")
    return word[-1:] + head[len(word):][:1]


def _scan_line(line: str, stack: list[str], lead: str) -> tuple[list[str], str]:
    """Scan one line in place on ``stack``. ``lead`` is what a continued line carries over, read
    only to look back from the first characters. Returns the delimiters of the heredocs the line
    opens, in order, and the ``lead`` for the next line."""
    opened: list[str] = []
    text = lead + line
    i = len(lead)
    while i < len(text):
        i = _STEPS.get(stack[-1], _step_code)(text, i, stack, opened)
    # only an escape steps past the end: a backslash in a comment or in single quotes continues nothing
    return opened, _carried(text) if i > len(text) else ""


def strip_heredocs(text: str) -> str:
    """The command with each heredoc body removed: its head stays, the lines up to the delimiter go."""
    out: list[str] = []
    pending: list[str] = []  # delimiters of the heredocs whose bodies come next, in order
    stack = ["top"]
    lead = ""
    for line in text.split("\n"):
        if pending:
            lead = ""
            if line.strip() == pending[0]:
                pending.pop(0)
            continue
        out.append(line)
        opened, lead = _scan_line(line, stack, lead)
        pending.extend(opened)
    return "\n".join(out)


def _outer_mask(text: str) -> str:
    """``text`` with quoted text and every ``$( ... )`` or backtick span blanked (same length)."""
    unquoted = QUOTED.sub(lambda m: " " * len(m.group(0)), text)  # a ``$(`` inside quotes opens nothing
    chars = list(unquoted)
    depth = 0  # open ``$(`` levels
    in_tick = False
    i = 0
    while i < len(chars):
        ch = chars[i]
        if ch == "`":
            in_tick = not in_tick
            chars[i] = " "
        elif depth == 0 and not in_tick and unquoted.startswith("$(", i):
            depth = 1
            chars[i] = chars[i + 1] = " "
            i += 1
        elif depth and ch == "(":
            depth += 1
            chars[i] = " "
        elif depth and ch == ")":
            depth -= 1
            chars[i] = " "
        elif depth or in_tick:
            chars[i] = " "
        i += 1
    return "".join(chars)


def pipe_stages(text: str) -> list[str]:
    """The stages of a pipeline: ``text`` split at its unquoted, outer single ``|``.

    ``||`` is not a pipe, nor an escaped ``\\|``, nor a pipe inside ``$( )`` or backticks.
    """
    masked = _outer_mask(text)  # same length, so the offsets agree
    stages: list[str] = []
    start = 0
    for i, ch in enumerate(masked):
        if ch != "|":
            continue
        if (i + 1 < len(masked) and masked[i + 1] == "|") or _escaped(masked, i):
            continue
        stages.append(text[start:i])
        start = i + 1
    stages.append(text[start:])
    return stages


def _escaped(text: str, i: int) -> bool:
    """Whether the character at ``i`` is escaped: an odd run of backslashes right before it."""
    run = 0
    j = i - 1
    while j >= 0 and text[j] == "\\":
        run += 1
        j -= 1
    return run % 2 == 1


def pipeline_labels(stages: list[tuple[str | None, str]]) -> list[str]:
    """The labels a pipeline adds, from its stages as ``(label, text)``; ``None`` is noise or a pure read.

    The first stage is its own command. A later stage counts when it does real work (``cat log | pytest`` is a
    test). A later stage that writes is an author step (``xargs rm``, ``xargs sed -i``, ``head x | tee y``), except
    a tee after a stage that did real work: it logs that stage, as a redirect after a command adds no step.
    Filters (``grep``, ``sort``, ``uniq``) after the first stage add nothing.
    """
    out: list[str] = []
    for i, (label, text) in enumerate(stages):
        if label is None:
            continue
        if i == 0 or label in PIPE_WORK:
            out.append(label)
        elif label == "author":
            logs_work = TEE.match(text) and any(prev in PIPE_WORK for prev, _ in stages[:i])
            if not logs_work:
                out.append(label)
    return out


_SUB_MARK = "__dokimi_sub__"  # what a command substitution leaves in the command it sits in: an argument, not a run
_SUB_WORD = f" {_SUB_MARK} "
PREFIX = re.compile(rf"""\s*(?:{_SUB_MARK}|[A-Za-z_]\w*=(?:"[^"]*"|'[^']*'|[^\s"'])*)(?:\s+|$)""")  # leading NAME=value sets a variable, a run's output names no tool


def split_substitutions(text: str, *, procs: bool = True) -> tuple[str, list[str]]:
    """``text`` with each command substitution replaced by ``SUB``, and the bodies of those commands.

    ``$(...)``, backticks and ``<(...)``/``>(...)`` run their command, so each body is labelled as a command of
    its own. Single quotes stop all of them; double quotes stop ``<(`` and ``>(`` but not ``$(`` or backticks.
    """
    out: list[str] = []
    bodies: list[str] = []
    in_single = in_double = False
    i = 0
    while i < len(text):
        ch = text[i]
        if in_single:
            in_single = ch != "'"
            out.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < len(text):
            out.append(text[i:i + 2])
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = True
        elif ch == '"':
            in_double = not in_double
        elif ch == "`" and text.find("`", i + 1) != -1:
            end = text.find("`", i + 1)
            bodies.append(text[i + 1:end])
            out.append(_SUB_WORD)
            i = end + 1
            continue
        elif text.startswith("$(", i) or (procs and not in_double and text.startswith(("<(", ">("), i)):
            end = close_of(text, i + 2)
            if end < len(text):  # an unclosed one opens nothing: its text stays literal
                if text.startswith("$((", i):  # arithmetic runs no command, but a $( inside it does
                    bodies.extend(split_substitutions(text[i + 2:end], procs=False)[1])  # bash rejects <( in $(( ))
                    out.append(_SUB_WORD)
                else:
                    bodies.append(text[i + 2:end])
                    out.append(_SUB_WORD)
                i = end + 1
                continue
        out.append(ch)
        i += 1
    return "".join(out), bodies


def command_labels(text: str) -> list[str]:
    """The labels of one command event; ``bash -c '...'`` counts as the command it runs.

    A command substitution is labelled as a command of its own, ahead of the command it sits in.
    """
    labels: list[str] = []
    for part in split_script(strip_heredocs(text)):
        wrapped = WRAPPED.match(part.text)
        if wrapped:
            labels.extend(command_labels(wrapped.group("s") if wrapped.group("s") is not None
                                         else wrapped.group("d")))
            continue
        outer, bodies = split_substitutions(part.text)
        for body in bodies:
            labels.extend(command_labels(body))
        labels.extend(pipeline_labels([(phase_of(stage), stage) for stage in pipe_stages(outer)]))
    return labels


def event_labels(event: dict[str, Any]) -> list[str]:
    """The labels one event adds to the main thread's graph (empty for noise and for probes)."""
    if event.get("denied"):
        return []  # a refused call ran nothing, whatever its kind
    kind = event.get("kind")
    if kind == "command":
        return command_labels(str(event.get("text") or ""))
    if kind == "read":
        return ["read"]
    if kind == "edit":
        return ["author"]
    if kind == "tool":
        name = str(event.get("name") or "").lower()
        return [TOOL_LABELS.get(name, name or "tool")]
    return []


def trace_path(events: Iterable[dict[str, Any]]) -> list[str]:
    """The main thread's labels in order, consecutive repeats collapsed."""
    path: list[str] = []
    for event in events:
        if event.get("agent") is not None:
            continue
        for label in event_labels(event):
            if not path or path[-1] != label:
                path.append(label)
    return path


def shape(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """The graph of one run: its path, hops, loops and how many labelled steps it took before collapsing."""
    events = list(events)
    steps = sum(len(event_labels(e)) for e in events if e.get("agent") is None)
    path = trace_path(events)
    counts = Counter(path)
    return {
        "path": path,
        "hops": len(path),
        "loops": len(path) - len(counts),
        "steps": steps,
        "labels": dict(counts.most_common()),
    }


