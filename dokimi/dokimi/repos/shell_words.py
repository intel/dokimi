# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Shell command words and literal shell invocation arguments. For :func:`~dokimi.repos.shell_walk.shell_reads`:
the command word past ``NAME=value``, a redirection and wrappers, whether it runs a directory builtin, and
the ``case ... esac`` a part opens or closes. It is also the one home of the shell name rules the probes, the choices and the
search read (``PYTHON``, ``PIP``, ``ASSIGN``, ``DOTTED``, and the two program names)."""

from __future__ import annotations

import posixpath
import re
import shlex
from collections.abc import Collection, Iterator, Sequence

from .shell_option_names import BASH_SET_OPTIONS, BASH_SHOPT_OPTIONS, SH_SET_OPTIONS, ZSH_OPTIONS
from .shell_split import substitution_end

_SYSTEM_BIN = {"/bin", "/usr/bin", "/usr/local/bin"}
# The shell names the probes, the choices, the search and the walk read; each rule has one home, here.
PYTHON = re.compile(r"python\d*(?:\.\d+)?|py|pypy\d*")  # an interpreter: ``python3.12``, the Windows launcher ``py``, ``pypy3``
PIP = re.compile(r"pip\d*(?:\.\d+)?")
ASSIGN = re.compile(r"[A-Za-z_]\w*\+?=")  # a NAME=value or NAME+=value word: a variable set for the command that follows
DOTTED = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")  # a dotted name: ``os.path``, ``scipy.linalg``
# a redirection word (``>``, ``2>err``, ``</dev/null``, ``&>>log``, ``{fd}>x``): group 1 is its attached target, if any
_REDIRECT = re.compile(r"(?:\d+|&|\{\w+\})?(?:>[>|&]?|<(?:<<?|[&>])?)(.*)", re.S)
_KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "!"}
# after these builtins the directory is not known: a directory stack, or a script that may run a ``cd``
_DIR_LOST = {"pushd", "popd", "eval", "source", "."}
_DIRS = {"cd"} | _DIR_LOST  # the builtins that change, or may change, the directory
_PREFIXES = {"builtin", "command", "time"}  # each runs the directory builtin named after it in this shell
# ``time`` is bash's keyword only as the first word, unquoted; else (``X=1 time``, ``\time``) it is /usr/bin/time, a child
_TIME = re.compile(r"\s*(?:(?:[{!]|if|then|else|elif|do|while|until)\s+)*time(?=\s|$)")
# a word after which a ``case`` is a command word; with ``)``, ``(`` and ``|`` always, else only at the start
_LEAD = _KEYWORDS | {"{", "time"}
# what a ``case`` count leaves out: quoted text and escapes (each one ``q``), then backtick and ``$( )`` substitutions
_QUOTED = re.compile(r"\\.|'[^']*'|\"(?:\\.|[^\"\\])*\"", re.S)
_SUBSTITUTION = re.compile(r"`[^`]*`|\$\(")
_EXPANDS = re.compile(r"[$`*?\[{]")  # a word the shell expands (``$V/bin/activate``, ``*/bin/activate``): not known here
# redirects apply in order: after ``2>/dev/null`` or ``2>file``, a ``1>&2`` sends stdout there too, away from the agent
_STDERR_TARGET = re.compile(r"(?<![^\s;&|(])2>>?(?!&)[ \t]*[^\s;&|<>()]+")
_STDOUT_TO_STDERR = re.compile(r"(?<![^\s;&|(])1?>&2(?!\d)")


def _stdout_after_stderr(text: str) -> bool:
    """Whether a ``2>file`` is followed on its line by ``>&2``; the next line is scanned once, not once per ``2>``."""
    pos, closer = 0, None
    while (target := _STDERR_TARGET.search(text, pos)) is not None:
        if closer is None or closer.start() < target.end():
            closer = _STDOUT_TO_STDERR.search(text, target.end())
            if closer is None:
                return False
        eol = text.find("\n", target.end())
        if eol == -1 or closer.start() < eol:
            return True
        pos = eol + 1  # the closer is on a later line: no other target on this one reaches it
    return False


def _time_keyword(text: str) -> bool:
    """Whether the command in ``text`` starts with bash's ``time`` keyword, which runs the rest in this shell."""
    return _TIME.match(text) is not None


def _run_name(name: str, via_env: bool) -> str | None:
    """The name a command runs as, or None when it is a directory builtin (``cd``, ``pushd``, ``eval``, ...) that does not run."""
    if via_env and (name == "cd" or name in _DIR_LOST):  # ``env cd x`` runs no builtin: nothing moves
        return None
    if "/" in name:  # ``/bin/cat`` is cat; ``./cat`` or ``/bin/cd`` is some other program
        name = posixpath.basename(name) if posixpath.dirname(name) in _SYSTEM_BIN else ""
        if name == "cd" or name in _DIR_LOST:
            return None
    return name


class _Dir(str):
    """A directory path whose first ``lock`` components are physical (a ``cd -P`` reached them): a later ``..`` after
    them stays, for :class:`~dokimi.repos.held_guidance.HeldGuidance` to follow, as bash's physical ``PWD`` has no link
    to collapse it against; a ``..`` after a name cd took logically collapses it."""

    lock: int


def _cd(here: str | None, args: list[str]) -> str | None:
    """The directory after ``cd <args>`` from ``here`` (``None``: unknown). ``cd`` takes a ``..`` by name, as bash
    does (``cd alias/..`` goes to the directory holding ``alias``'s name), unless ``-P`` asks for the physical one,
    whose ``..`` stays for :class:`~dokimi.repos.held_guidance.HeldGuidance` to follow, and so does a ``..`` of a
    later ``cd`` that goes back past it (``cd -P alias/.. && cd ..``: a :class:`_Dir`'s physical part)."""
    rest, physical = list(args), False
    while rest and rest[0] in ("-L", "-P", "-e", "-@"):
        option = rest.pop(0)
        physical = option == "-P" or (physical and option != "-L")  # the last of -L and -P decides
    if rest and rest[0] == "--":
        rest.pop(0)
    if len(rest) != 1 or rest[0] == "-" or rest[0].startswith("~"):
        return None  # home, the previous directory, or something we do not track
    target = rest[0]
    if target.startswith("/"):
        lead, base, lock = "/", [], 0
    elif here is None:
        return None
    else:
        lead, base, lock = "/" if here.startswith("/") else "", [p for p in here.split("/") if p not in ("", ".")], getattr(here, "lock", 0)
    lock = _walk(lead, base, lock, target, physical)
    path = _Dir(lead + "/".join(base) or ".")
    path.lock = len(base) if physical else lock
    return path


def _walk(lead: str, base: list[str], lock: int, target: str, physical: bool) -> int:
    """Append the components of ``target`` to ``base`` (``cd``'s ``..`` as :func:`_cd` says), and return the new count
    of leading physical components, ``lock``."""
    for part in target.split("/"):
        if part in ("", "."):
            continue
        if part != ".." or physical:
            base.append(part)
        elif len(base) > lock and base[-1] != "..":
            base.pop()  # a name cd took logically: its ``..`` leaves it
        elif not (lead and not base):  # at the root a ``..`` stays there
            base.append(part)
            lock = len(base)
        lock = min(lock, len(base))
    return lock


def _runs_dir(outer: str, dirs: Collection[str] = _DIRS, functions: Collection[str] = ()) -> bool:
    """Whether a part's text, or its outer text (:class:`~dokimi.repos.shell_split.Part`), runs a directory builtin, as
    ``cd $(...)`` and ``X="a b" cd "$D"`` do, or may (:func:`_may_run_dir`), but for a virtualenv's activate
    (``source .venv/bin/activate > /dev/null``: :func:`activates_virtualenv`); a subshell ``(cd x; ...)`` has no such
    text, so it changes nothing outside itself. Text shlex cannot split is read word by word (:func:`_unquoted`): its
    command word counts, and when a quote up to it does not close (``X="a b c" cd``), any builtin's name in it counts.
    ``dirs`` are those names: ``_DIRS``, and the script's functions that name one (``f > log`` of ``f() { cd x; }``);
    ``functions`` are all the script's functions: one named like a wrapper runs, not the wrapper (``command "$D"``)."""
    try:
        words, told = shlex.split(outer), None
    except ValueError:
        raw = outer.split()
        words, told = _unquoted(raw), [_unquote(w) is not None for w in raw]
    rest, timed = words, _time_keyword(outer)
    while rest and (rest[0] in _KEYWORDS or rest[0] == "{"):
        rest = rest[1:]
    rest, via_env, _, bypassed = _command_words(rest, timed, functions)
    if rest and rest[0] in functions and not bypassed:  # a function's call: it moves the shell when it is in ``dirs``
        return rest[0] in dirs
    at = _command_at(rest, timed)
    if at is None or at >= len(rest):
        return False
    if told is not None and not all(told[:len(words) - len(rest) + at + 1]):
        return any(w in dirs for w in words)
    return not via_env and rest[at] in dirs and not activates_virtualenv(rest[at], rest[at + 1:], literal=True)


def _may_run_dir(words: list[str], timed: bool) -> bool:
    """The rule for a part the walker does not fully follow: its unquoted ``words``, from the name on, start with a
    ``builtin``, ``command`` or ``time`` (``timed``: the keyword) that :func:`_command_words` did not skip, as an option
    comes first (``time -p cd sub``, ``command -p cd``, ``builtin -- cd``), and the command word after it names a
    directory builtin."""
    at = _command_at(words, timed)
    return at is not None and 0 < at < len(words) and words[at] in _DIRS


def _command_at(words: list[str], timed: bool) -> int | None:
    """The index of the command word in unquoted ``words``, past ``builtin``, ``command`` and, when ``timed``, a first
    ``time``, with their options (``time -p``, ``command -p``, ``--``), redirections and, after ``time``, ``NAME=value``
    words; None for ``command -v`` / ``-V``, which only describes the command. Any dash word is taken as an option
    here (``time -x cd``), as this only decides whether a directory may be lost."""
    at: int | None = 0
    while at is not None and at < len(words) and _prefix(words[at], timed and at == 0):
        at = _past_prefix(words, at)
    return at


def _past_prefix(words: list[str], at: int) -> int | None:
    """The index past the prefix ``words[at]`` and the options, redirections and, after ``time``, ``NAME=value`` words
    that follow it in any order (``command > log -p cd``, ``time -p X=1 cd``); None for ``command -v`` / ``-V``."""
    prefix, at, options = words[at], at + 1, True
    while at < len(words):
        word = words[at]
        if options and word.startswith("-") and word != "-":
            if prefix == "command" and set(word) & {"v", "V"}:
                return None
            at, options = at + 1, word != "--"  # past ``--`` a word is no option
        elif (past := _past_redirections(words, at, prefix == "time")) > at:
            at = past  # the keyword times a whole simple command, its assignments too
        else:
            break
    return at


def _past_time_options(words: list[str], at: int) -> int:
    """The index past the options of bash's ``time`` keyword from ``at`` on: one ``-p``, then one ``--``, which its
    lexer reads right after the keyword; any other word, ``-x``, ``--help`` or a second ``-p``, is the command's name."""
    if words[at:at + 1] == ["-p"]:
        at += 1
    return at + 1 if words[at:at + 1] == ["--"] else at


def _past_redirections(words: list[str], at: int, assignments: bool = True) -> int:
    """The index of the first word of ``words`` from ``at`` on that is neither a redirection (``> log``, ``2>err``,
    which is no command word) nor, when ``assignments``, ``NAME=value``."""
    while at < len(words):
        if assignments and ASSIGN.match(words[at]):
            at += 1
        elif m := _REDIRECT.fullmatch(words[at]):
            at += 1 if m.group(1) else 2  # its target is attached, or the next word
        else:
            break
    return min(at, len(words))


def _prefix_runs_dir(words: list[str], timed: bool) -> bool:
    """Whether ``words`` start with ``builtin``, ``command`` or bash's ``time`` (``timed``) and then a directory builtin,
    which the prefix runs in this shell; past ``time``, ``NAME=value`` words may come first (``time X=1 cd sub``), and
    redirections past any of them."""
    if not _prefix(words[0], timed):
        return False
    at = _past_redirections(words, 1, words[0] == "time")
    return at < len(words) and words[at] in _DIRS


def system_program(word: str) -> str:
    """The program a word names when it is a bare name or a system path (``env``, ``/usr/bin/env``); ``""`` for a
    path elsewhere (``./env``), which is some program of the repository, not the one the system has."""
    return posixpath.basename(word) if posixpath.dirname(word) in ("", *_SYSTEM_BIN) else ""


def program_name(word: str) -> str:
    """A program's name as the shell or PowerShell finds it: no directory, no ``.exe``, no case."""
    name = posixpath.basename(word.replace("\\", "/")).casefold()
    return name[:-4] if name.endswith(".exe") else name


def _unquoted(words: list[str]) -> list[str]:
    """Words split at blanks, each with its quotes and backslash escapes removed and nothing expanded (``"cd"``,
    ``'cd'``, ``\\cd`` and ``c"d"`` are ``cd``; ``"$D"`` is ``$D``), as ``shlex.split`` gives them; a word
    whose quotes do not close here (``"a b"`` split at its blank) stays as it is."""
    return [w if (u := _unquote(w)) is None else u for w in words]


def _unquote(word: str) -> str | None:
    """``word`` with its quotes and escapes removed, as :func:`_unquoted` does; None when its quote does not close."""
    try:
        split = shlex.split(word)
    except ValueError:
        return None
    return split[0] if len(split) == 1 else None


def _prefix(word: str, timed: bool) -> bool:
    """Whether ``word`` is ``builtin``, ``command``, or ``time`` as bash's keyword (``timed``), which run what follows."""
    return word in _PREFIXES and (word != "time" or timed)


def _command_words(words: list[str], timed: bool, functions: Collection[str] = ()) -> tuple[list[str], bool, bool, bool]:
    """The words from the command's name on; whether ``env``, /usr/bin/time or ``command`` runs it as a child (but for
    ``command``'s builtins); whether that ``env`` changes directory (``-C`` / ``--chdir``); and whether the name is not
    looked up as a shell function: after ``builtin`` or ``command`` (``command cd sub`` runs the builtin, also with a
    function ``cd``), as a child's, or the ``time`` keyword itself. ``NAME=value`` words, redirections (``> log cd
    sub``), ``builtin`` or ``command`` before a directory builtin (which runs it), ``command`` before another name
    (:func:`_runs_program`), a first ``time`` (``timed``: the keyword, which runs what it times here) with its options
    (:func:`_past_time_options`), assignments and redirections (``time X=1 cat a``; not before a directory builtin after
    an option, ``time -p cd``, which stays for :func:`_may_run_dir`), /usr/bin/time (``X=1 time cat a``, ``\\time cat
    a``; the word after it is the name, so an option or an assignment there names no printer), and ``env`` with its
    options and assignments come before the name and are skipped; not such a wrapper that is one of the script's
    ``functions`` (``command() { ...; }; command cat a`` runs the function), but for the keyword. Past ``env`` the
    next word is a program's name, never a shell builtin: ``env command cat a`` and ``env builtin cd x`` run the
    programs ``command`` and ``builtin``, which do not exist, so ``command`` and ``builtin`` stay as the name there
    (``env time cat a`` runs /usr/bin/time, which does). ``words`` are unquoted: ``shlex.split``'s, or
    :func:`_unquoted`'s for a part shlex does not split."""
    via_env = chdir = bypassed = child = False
    while words:
        if ASSIGN.match(words[0]) or _REDIRECT.fullmatch(words[0]):
            words = words[_past_redirections(words, 0):]
        elif words[0] in functions and not bypassed and not (timed and words[0] == "time"):
            break  # the function runs, whatever its name wraps
        elif not child and _prefix_runs_dir(words, timed):  # ``./command`` is a program
            words, bypassed = words[1:], words[0] != "time"
        elif timed and words[0] == "time" and (at := _past_time(words)):
            words = words[at:]
        elif not timed and system_program(words[0]) == "time":
            return words[1:], True, chdir, True  # a child runs the next word as a program (``X=1`` too): no builtin moves here
        elif not child and _runs_program(words):
            words, via_env, bypassed = words[1:], True, True
        elif system_program(words[0]) == "env":
            words, moves = _past_env(words[1:])
            via_env, bypassed, chdir, child = True, True, chdir or moves, True
        else:
            bypassed |= timed and words[0] == "time"  # the keyword left for ``time -p cd``: no function of its name runs
            break
        timed = False  # past the first word, ``time`` is a program
    return words, via_env, chdir, bypassed


def _past_env(words: list[str]) -> tuple[list[str], bool]:
    """The words after ``env`` past its options and assignments, and whether an option changes directory (``-C``)."""
    chdir = False
    while words and (words[0].startswith("-") or ASSIGN.match(words[0])):
        opt = words[0]
        chdir |= opt.startswith(("-C", "--chdir"))
        words = words[2:] if opt in ("-C", "-u", "--chdir", "--unset") else words[1:]  # these take the next word as a value
    return words, chdir


def _runs_program(words: list[str]) -> bool:
    """Whether ``words`` are ``command`` and a command's name (``command cat a``), which it runs as a builtin or a
    program, never as the shell function of that name; not before an option (``command -v``), ``NAME=value``, a
    redirection or another prefix, which stay as they are (a directory builtin after it: :func:`_prefix_runs_dir`)."""
    return words[0] == "command" and len(words) > 1 and not (
        words[1].startswith("-") or ASSIGN.match(words[1]) or _REDIRECT.fullmatch(words[1]) or words[1] in _PREFIXES)


def _past_time(words: list[str]) -> int:
    """The index of the command bash's ``time`` keyword (``words[0]``) times, past its options
    (:func:`_past_time_options`; ``time -x cat a`` runs ``-x``), then ``NAME=value`` words and redirections; 0 when a
    directory builtin comes after an option, also one bash takes as the name (``time -p cd sub``, ``time -x cd sub``,
    ``time > log -p cd sub``), which stays for :func:`_may_run_dir`: the directory is lost."""
    at = _past_redirections(words, _past_time_options(words, 1))
    loose = _past_prefix(words, 0)  # every dash word an option, in any order
    return 0 if any(i is not None and i < len(words) and words[i] in _DIRS for i in (at, loose)) else at


def activates_virtualenv(name: str, args: list[str], literal: bool = False) -> bool:
    """Whether ``name`` and its unquoted ``args`` are ``source`` or ``.`` of a virtualenv's activate script and nothing
    more but redirections (``> /dev/null``): one operand whose last two components are ``bin/activate``
    (``.venv/bin/activate``, ``"/opt/v/bin/activate"``); ``literal``: one with no expansion (not ``$V/bin/activate``), for
    a part the walker does not split itself (:func:`_runs_dir`). Assumed to move no shell: the scripts venv, virtualenv
    and uv write set variables and ``PATH`` and run no ``cd``."""
    operands = _operands(args)
    return (name in ("source", ".") and len(operands) == 1 and operands[0].split("/")[-2:] == ["bin", "activate"]
            and not (literal and _EXPANDS.search(operands[0])))


def _operands(args: list[str]) -> list[str]:
    """``args`` past their redirections (``> log``, ``2>&1``), which are no operands."""
    out, at = [], 0
    while (at := _past_redirections(args, at, False)) < len(args):
        out.append(args[at])
        at += 1
    return out


def _is_cd(part: str) -> bool:
    """Whether ``part`` runs the ``cd`` builtin, past what the walker skips (``time cd``, ``X=1 cd``, ``"cd"``; not
    ``env cd``, nor ``X=1 time cd`` or ``\\time cd``, which run /usr/bin/time)."""
    words, via_env, _, _ = _command_words(_split(part), _time_keyword(part))
    return words[:1] == ["cd"] and not via_env


def _is_activate(part: str) -> bool:
    """Whether ``part`` sources a virtualenv's activate script (:func:`activates_virtualenv`), past what the walker skips; a
    quoted operand is one word (``source 'my env/bin/activate'``), as the walker reads it."""
    words, via_env, _, _ = _command_words(_split(part), _time_keyword(part))
    return not via_env and bool(words) and activates_virtualenv(words[0], words[1:])


def _split(part: str) -> list[str]:
    """``part``'s words as the walker splits them, with ``shlex.split``; :func:`_unquoted` words at its blanks when
    shlex cannot (a quote that does not close, a trailing backslash: ``cd sub\\``)."""
    try:
        return shlex.split(part)
    except ValueError:
        return _unquoted(part.split())


def _loses(name: str, words: list[str], conditional: bool, timed: bool, via_env: bool = False) -> bool:
    """Whether the followed command ``words``, run as ``name``, leaves the directory not known: a ``pushd``, ``popd``,
    ``eval``, ``source`` or ``.`` (not of an activate script, :func:`activates_virtualenv`), a ``cd`` that may not run
    (``conditional``), or a part not fully followed (:func:`_may_run_dir`), but for one a child runs (``via_env``:
    ``env command -p cd sub`` runs a program, so it moves no shell)."""
    if name in _DIR_LOST:
        return not activates_virtualenv(name, words[1:])
    return (conditional and name == "cd") or (not via_env and _may_run_dir(words, timed))


def _case_tokens(text: str) -> list[str]:
    """The words and ``(``, ``)``, ``|`` of a part's ``text`` that the shell reads as syntax: a quoted or escaped
    word (``"case"``, ``\\case``) is none, and a substitution's text is left out, its parentheses counted as
    :func:`~dokimi.repos.shell_split.split_script` counts them (``$(case $x in (a) echo;; esac)``)."""
    return re.findall(r"[()|]|[^\s()|]+", _unsubstituted(_QUOTED.sub("q", text)))


def _unsubstituted(text: str) -> str:
    """``text`` with each backtick or ``$( )`` substitution one ``q``; a ``$(`` that does not close runs to the end, as
    the splitter keeps the rest of the script in it."""
    out, at = [], 0
    while m := _SUBSTITUTION.search(text, at):
        out.append(text[at:m.start()] + "q")
        at = m.end() if m.group() != "$(" else substitution_end(text, m.end())
    return "".join(out) + text[at:]


def _case_opens(text: str) -> int:
    """How many ``case ... esac`` open in a part's ``text``: a ``case`` as a command word (first, past ``{``, ``time``
    and the keywords, or after ``(``, ``|`` or a pattern's ``)``), not followed by ``)`` or ``|``, which ends a pattern
    (``a|case)``). A miscount is on the side of more: ``case`` after any ``|`` counts."""
    tokens, opens, command = _case_tokens(text), 0, True
    for tok, nxt in zip(tokens, [*tokens[1:], ""], strict=True):
        opens += command and tok == "case" and nxt not in (")", "|")
        command = tok in ("(", ")", "|") or (command and tok in _LEAD)
    return opens


def _case_closes(text: str) -> bool:
    """Whether a part's ``text`` starts with ``esac`` as a word of syntax, past ``{``, ``time`` and the keywords."""
    tokens = _case_tokens(text)
    while tokens[:1] and tokens[0] in _LEAD:
        tokens = tokens[1:]
    return tokens[:1] == ["esac"]


_SHELL_SHORT_FLAGS = re.compile(r"[-+][abcefhiklmnoprstuvxBCDEHOPT]+")
_ZSH_SHORT_FLAGS = re.compile(r"[-+]([abcefhiklmnprstuvxBCDEHOPTX]*)(?:o(.*))?")
_SHELL_LONG_FLAGS = {"--login", "--noprofile", "--norc", "--posix", "--restricted", "--verbose"}
_SHELL_STARTUP_OPTIONS = {"bash": BASH_SET_OPTIONS, "sh": SH_SET_OPTIONS}


def _shell_flags(arg: str, options: Iterator[str], noexec: bool, set_options: frozenset[str]) -> bool | None:
    """The no-execute setting after one short option group, or None if the group stops parsing."""
    enabled = arg[0] == "-"
    for flag in arg[1:]:
        if flag == "n":
            noexec = enabled
        elif flag == "D":  # dump strings
            return None
        elif flag in ("o", "O"):
            value = next(options, "")
            if value not in (set_options if flag == "o" else BASH_SHOPT_OPTIONS):
                return None
            if flag == "o" and value == "noexec":
                noexec = enabled
    return noexec


def _zsh_option_name(name: str) -> str | None:
    normalized = name.lower().replace("_", "")
    if normalized in ZSH_OPTIONS or normalized.removeprefix("no") in ZSH_OPTIONS:
        return normalized
    return None


def _zsh_flags(arg: str, options: Iterator[str]) -> tuple[str, str] | None:
    """The short flags and optional named option, or None for an invalid option."""
    if arg.startswith("--"):
        flags, name = "", arg[2:]
    else:
        match = _ZSH_SHORT_FLAGS.fullmatch(arg)
        if match is None:
            return None
        flags, name = match.groups()
        if name is None:
            return flags, ""
        if not name:
            name = next(options, "")
    normalized = _zsh_option_name(name)
    return (flags, normalized) if normalized is not None else None


def _zsh_script(args: Sequence[str]) -> str | None:
    use_command = noexec = False
    options = iter(args)
    for arg in options:
        if arg in ("-", "--"):
            return next(options, None) if use_command and not noexec else None
        if not arg.startswith(("-", "+")):
            return arg if use_command and not noexec else None
        if (group := _zsh_flags(arg, options)) is None:
            return None
        flags, name = group
        enabled = arg[0] == "-"
        use_command |= "c" in flags
        if name in {"exec", "noexec"} or "n" in flags:
            noexec = enabled != (name == "exec")
    return None


def literal_shell_script(name: str, args: Sequence[str]) -> str | None:
    """The command string of a literal shell invocation with ``-c``, past options and before positional arguments."""
    if name == "zsh":
        return _zsh_script(args)
    set_options = _SHELL_STARTUP_OPTIONS.get(name)
    if set_options is None:
        return None
    use_command = noexec = False
    options = iter(args)
    for arg in options:
        if arg in ("-", "--"):
            return next(options, None) if use_command and not noexec else None
        if arg in _SHELL_LONG_FLAGS:
            continue
        if not _SHELL_SHORT_FLAGS.fullmatch(arg):
            return arg if use_command and not noexec and not arg.startswith(("-", "+")) else None
        use_command |= "c" in arg
        setting = _shell_flags(arg, options, noexec, set_options)
        if setting is None:
            return None
        noexec = setting
    return None
