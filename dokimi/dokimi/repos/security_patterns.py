# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Regex pieces of the command rules of :mod:`dokimi.repos.security`, kept apart for the length of that file.

A rule's scan must be linear in the length of the command line: it starts at one place of each segment of the line, not at every keyword, so a line of repeated keywords is read once (#688, #1269).
"""

from __future__ import annotations

#: Blanks between the words of one command: a newline ends the command (``rm -rf build`` then ``cat /etc/x``).
BLANKS = r"[^\S\n]+"
#: The quote that may open or close an option's value, escaped inside a quoted command (``bash -c "docker run -v \\"/:/h\\" i"``).
QUOTE = r"(?:\\?[\"'])?"
#: Between a docker option and its value: ``=`` or blanks of the line, then a quote. No newline: the next line is another command, and a continuation is joined before a rule reads it (#2010).
OPTION_VALUE = r"(?:=|" + BLANKS + r")" + QUOTE
SYSTEM_DIRS = "etc|usr|var|home|root|opt|bin|sbin|lib|lib64|boot|srv|dev|sys|proc"
#: A path under a system directory with one of these components is routine cleanup (apt lists, pip
#: and conda caches, an installed package), not the directory: ``/var/lib/apt/lists/*``, ``/root/.cache/pip``.
CLEANUP_PARTS = r"\.?cache|lists|pkgs|tmp|site-packages|dist-packages|__pycache__"
#: A pip option whose value is a URL that is no package (an index or a links page).
PIP_URL_OPTS = r"-i|-f|--index-url|--extra-index-url|--find-links"
#: ``pip install`` followed by a blank. unpinned-install starts at the first one after the start of its segment (a newline, `;`, `&`, `|`)
#: or after the option word `-i=` that stops the words of an earlier one (:data:`PIP_STUCK`): a later one reads the same words from there (#1269).
PIP_INSTALL = r"\bpip3?" + BLANKS + r"install\b(?=" + BLANKS + r")"
#: A package word that is a URL, has git+ in it, or is the system guard's override.
PIP_TARGET = r"(?:[^\s;&|]*git\+|[\"']?https?://|--break-system-packages\b)"
#: The words after ``install``, up to a target, read once and not given back: an index or links option takes its URL value as one word.
PIP_WORDS = (r"(?:" + BLANKS + r"(?!" + PIP_TARGET + r")(?:(?:" + PIP_URL_OPTS + r")(?:" + BLANKS + r"|=)[^\s;&|]+"
             r"|(?!(?:" + PIP_URL_OPTS + r")(?:[\s=;&|]|$))[^\s;&|]+))*+")
#: The option word `-i=` that no word can follow, where :data:`PIP_WORDS` ends. A `-i=` taken as the value of `-i` is no such word, so a line of `-i -i=` is read once (#1269).
PIP_STUCK = BLANKS + r"(?:" + PIP_URL_OPTS + r")=(?!\S)"
#: pipe-to-shell starts at the first download of a segment (up to `|`, `;` or `&`): a later one reaches the same `|` (#1269).
DOWNLOAD = r"\b(?:curl|wget)\b"

#: The git and docker openers of history-rewrite, hook-bypass and container-escape, kept here for the length of security.py (#1116, #1267, #1349).
_NL = r"[^\S\n]"  # whitespace but the newline
# the path of a piped shell, and `env` with a path, read one component at a time: the shell's name may follow any slash (`a/sh/b/sh`), and a word of `/` is read once (#1352)
_SHELL_PATH = r"(?:[^\s/]*/)*(?:env\s+(?:[^\s/]*/)*)?"
# The argument of `-C` never holds a `git` word that ends it (`git`, `a/git`, `a.git`, `core.foo=git`): that `git` starts the same opener from there, so a chain of
# `git -C a.git -C core.foo=git ...` is read from its first `git` once, not from every one (#1116).
_ARG = r"(?!\S*\bgit\s)[^\s-]\S*"
# The start of any other option, which never ends in a `git` word either (`-a/git`, `-x.git`): the chain `git -a/git -a/git ...` is read from its first `git` once (#1213).
_OPT = r"-(?!\S*\bgit\s)"
_GIT_OPT = r"(?:-[Cc]\s+" + _ARG + r"\s+|" + _OPT + r"\S+\s+)"
_GIT_OPT_NO_NL = r"(?:-[Cc]" + _NL + r"+" + _ARG + _NL + r"+|" + _OPT + r"\S+" + _NL + r"+)"
# an option with a newline in one of its gaps
_GIT_OPT_NL = (r"(?:-[Cc]" + _NL + r"*\n\s*" + _ARG + r"\s+|-[Cc]" + _NL + r"+" + _ARG + _NL + r"*\n\s*|-\S+" + _NL + r"*\n\s*)")
# `git [options] push` within one line, ending at its first `push` word: `-C` is taken alone before it takes `push` as its argument (#1267)
_GIT_PUSH = r"(?>\bgit" + _NL + r"+(?:" + _OPT + r"\S+" + _NL + r"+|-[Cc]" + _NL + r"+" + _ARG + _NL + r"+)*?push\b)"
# an option of `_GIT_OPT` with a newline in one of its gaps: with `_GIT_OPT_NO_NL` it splits `_GIT_OPT` into the options that end a line and those that do not
_GIT_OPT_SEP = (r"(?:-[Cc]" + _NL + r"*\n\s*" + _ARG + r"\s+|-[Cc]" + _NL + r"+" + _ARG + _NL + r"*\n\s*|" + _OPT + r"\S+" + _NL + r"*\n\s*)")


def _tail_after_separator(opt: str, sep: str, no_sep: str, sub: str) -> str:
    """The options after an opener's first newline (or `;`, `&`, `|`) up to ``sub``, an end tried at the first ``sub`` of each stretch between separators only (#1349).

    ``opt`` is one option, ``sep`` one that holds a separator in a word or a gap, ``no_sep`` one that holds none, with `-C` taken alone before it takes a word as its argument (the first end is the one found). Two ends of a stretch without a separator share their closers,
    which read to the stretch's end: the later one finds a closer only where the first does, so a chain of `-C push` after `git` and a newline is read once, not from every `push`.
    A later stretch starts after an option with a separator and has its own closers: the options up to the last separator are read as ``opt``, and the stretch after it ends at its first ``sub``.
    """
    return r"(?:(?:" + opt + r")*(?:" + sep + r"))?(?>(?:" + no_sep + r")*?" + sub + r"\b)"


_GIT_OPT_NO_NL_WORD_FIRST = r"(?:" + _OPT + r"\S+" + _NL + r"+|-[Cc]" + _NL + r"+" + _ARG + _NL + r"+)"
_GIT_PUSH_ACROSS_LINES = (
    r"\bgit(?:" + _NL + r"*\n\s*|" + _NL + r"+" + _GIT_OPT_NO_NL + r"*" + _GIT_OPT_NL + r")" + _tail_after_separator(_GIT_OPT, _GIT_OPT_SEP, _GIT_OPT_NO_NL_WORD_FIRST, "push"))
_DOCKER_RUN = r"\bdocker\s+(?:container\s+)?(?:run|create)\b"
_DOCKER_RUN_ACROSS_LINES = (r"\bdocker(?:" + _NL + r"*\n\s*(?:container\s+)?|" + _NL + r"+container" + _NL + r"*\n\s*)(?:run|create)\b")
_COMMIT_ARG = _ARG
_COMMIT_ARG_LOCAL = r"(?!\S*\bgit\s)[^\s;&|-][^\s;&|]*"
_COMMIT_OPT = r"(?:-[Cc]\s+" + _COMMIT_ARG + r"\s+|" + _OPT + r"\S+\s+)"
_COMMIT_OPT_LOCAL = r"(?:-[Cc]" + _NL + r"+" + _COMMIT_ARG_LOCAL + _NL + r"+|" + _OPT + r"[^\s;&|]+" + _NL + r"+)"
# the same options with the word first, for the lazy loop of `local` below: `-C` followed by the subcommand's name ends the opener at that name
_COMMIT_OPT_LOCAL_WORD_FIRST = r"(?:" + _OPT + r"[^\s;&|]+" + _NL + r"+|-[Cc]" + _NL + r"+" + _COMMIT_ARG_LOCAL + _NL + r"+)"
# an option of `_COMMIT_OPT` with a `;`, `&`, `|` in a word or a newline in a gap: with `_COMMIT_OPT_LOCAL` it splits `_COMMIT_OPT` into the options that end a segment and those that do not
_COMMIT_OPT_SEP = (
    r"(?:-[Cc]" + _NL + r"*\n\s*" + _COMMIT_ARG + r"\s+|-[Cc]" + _NL + r"+(?=\S*[;&|])" + _COMMIT_ARG + r"\s+|-[Cc]" + _NL + r"+" + _COMMIT_ARG_LOCAL + _NL + r"*\n\s*|"
    + _OPT + r"(?=\S*[;&|])\S+\s+|" + _OPT + r"[^\s;&|]+" + _NL + r"*\n\s*)")
_COMMIT_CLOSERS = r"[^;&|\n]*(?:\s-[aqsv]*n[aqsvn]*(?:[mFC]\S*)?(?=[\s\"';&|)`]|$)|--no-verify\b)"

#: secret-read's start inside a word: a `/` of the word, then a later `/.ssh` and the like. The first `/` of the word reaches every `/.name` that a later `/` does,
#: so the scan starts at the word's start and no later: a word of repeated path parts is read once (#688).
SECRET_WORD_START = r"(?<!\S)[^\s/]*+/\S*?"

# a short flag word with an `r`, taken whole: a blank follows it, so the word ends at the end of its letters (#1350)
_RM_FLAG = r"(?:-(?=[a-z]*r)[a-z]++|--recursive)"
# the words after the recursive flag, up to a target: /, /*, ~, ~/, $HOME[/][*] or a system directory, bare or with a path under it that is no cache
_RM_TARGET = (
    r"(?:[^\s;&|]+" + BLANKS + r")*?[\"']?"
    r"(?:/\*?|(?:~|\$HOME|\$\{HOME(?:[:#%/^,?+=-][^}\s;&|\"'`()]*)?\})(?:/\.\.)*/?\*?|/(?:" + SYSTEM_DIRS + r")"
    r"(?!(?![^\s;&|\"']*\.\.)[^\s;&|\"']*/(?:" + CLEANUP_PARTS + r")(?:/|[\s;&|\"')`]|$))(?:/[^\s;&|\"']*)?)"
    r"[\"']?(?=[\s;&|)`]|$)")
# `rm`, flags none of which holds a `;`, `&` or `|`, and the first recursive flag
_RM_OPEN = r"\brm" + BLANKS + r"(?:-[^\s;&|]+" + BLANKS + r")*?" + _RM_FLAG + BLANKS
# `rm` and the flag words after it, none of which holds a `;`, `&` or `|`: an `rm` that ends one of these words (`-x-rm`) reads the words after it, which the first `rm` has read (#1351)
_RM_CHAIN = r"\brm" + BLANKS + r"(?:-[^\s;&|]+" + BLANKS + r")*+"
# a flag word with no `;`, `&` or `|`, and one that holds one
_RM_PLAIN_WORD = r"-[^\s;&|]+" + BLANKS
_RM_SEPARATOR_WORD = r"-[^\s;&|]*[;&|]\S*" + BLANKS
# `rm`, flags up to one that holds a `;`, `&` or `|`, then flag words of any kind up to the first recursive one and a target
# a target starts with no `-`, so none lies among flag words: the flags before the last separator word of that run find none, and the first recursive flag after it tries the target once (#1432)
_RM_SEPARATED_FLAG = (
    r"\brm" + BLANKS + r"(?>(?:-[^\s;&|]+" + BLANKS + r")*)(?=-[^\s;&|]*[;&|])-\S+" + BLANKS
    + r"(?:(?:" + _RM_PLAIN_WORD + r")*+" + _RM_SEPARATOR_WORD + r")*+(?:(?!" + _RM_FLAG + BLANKS + r")" + _RM_PLAIN_WORD + r")*+" + _RM_FLAG + BLANKS + _RM_TARGET)
#: ``rm`` with a recursive flag, then a target among the words. A later `rm` of a segment finds its target only where the first `rm` that has a recursive flag does,
#: so the scan starts there and no later; a flag word that holds a `;`, `&` or `|` ends the segment inside the flags, which the second branch reads from the `rm` words a chain has not read (#688, #1351).
RM_RECURSIVE = (
    r"(?:^|[;&|\n])(?>(?:(?!" + _RM_OPEN + r")(?:" + _RM_CHAIN + r"|[^;&|\n]))*)(?>" + _RM_OPEN + r")" + _RM_TARGET
    + r"|(?:^|[;&|\n])(?>(?:(?!" + _RM_SEPARATED_FLAG + r")(?:" + _RM_CHAIN + r"|[^;&|\n]))*)" + _RM_SEPARATED_FLAG)
