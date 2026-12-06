# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The shell words of an install command's arguments, each with its spelling as written (#1303)."""

from __future__ import annotations

import re
import shlex

from .own_comma import own_comma

VERSION_ONLY = re.compile(r"v?\d[\d.]*")
REDIRECT = re.compile(r"(?:\d|&)?(?:>>?|<)")  # a redirection operator, with its file descriptor

# A word's characters are tracked by position: each one the lexer keeps is replaced by two private-use characters, the
# high and the low half of its index, so the text may be as long as a bundled file (6400 * 6400 positions).
HIGH = 0xE000  # 6400 code points from here
LOW = 0xF0000  # 6400 code points from here
HALF = 6400
SHELL_SPECIAL = frozenset(" \t\r\n'\"\\();<>|&")  # what the shell lexer reads as a separator, quote or escape


def _spelled(token: str, source: str) -> str:
    """``token`` with each tracked pair of placeholders replaced by the character of ``source`` it stands for."""
    out: list[str] = []
    i = 0
    while i < len(token):
        c = token[i]
        if HIGH <= ord(c) < HIGH + HALF and i + 1 < len(token) and LOW <= ord(token[i + 1]) < LOW + HALF:
            out.append(source[(ord(c) - HIGH) * HALF + ord(token[i + 1]) - LOW])
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _tokens(
    rest: str, discard_attached: frozenset[str], raw: str | None = None,
) -> list[tuple[str, str]]:
    """``(token, as written)`` for each shell token of ``rest``, without an attached option value (``--target=build,``:
    its comma is the value's). ``raw`` is ``rest`` before folding, of the same length: each character the lexer keeps
    in a word is tracked to its place in ``raw``, so a quote, an escape or a separator that folding made does not
    shift the words (#1303). Without ``raw`` the word is its own spelling."""
    # a ``<placeholder>/`` path is one word: its ``<`` and ``>`` are not redirects (same length, so ``raw`` still lines up)
    rest = re.sub(r"(?<!\S)<[A-Za-z][\w-]*>(?=/)", lambda m: "_" * len(m.group()), rest)
    tracked = raw is not None and len(raw) == len(rest) <= HALF * HALF
    # a private-use character of the text is encoded like any other, so it never reads as a placeholder
    text = "".join(
        c if c in SHELL_SPECIAL else chr(HIGH + i // HALF) + chr(LOW + i % HALF) for i, c in enumerate(rest)
    ) if tracked else rest
    text = re.sub(r"\\\r?\n", " ", text)  # a continued line is the same command
    try:
        # punctuation_chars: an unquoted ``>`` or ``<`` is a token of its own, so ``numpy>install.log`` is
        # ``numpy`` and a redirect; a quoted one stays inside its word
        lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError:  # an unbalanced quote: split on whitespace, as the words are written
        tokens = text.split()

    pairs = [(_spelled(t, rest), _spelled(t, raw or "")) for t in tokens] if tracked else [(t, t) for t in tokens]
    # a redirect's target stays: ``>--target=build flask`` writes a file of that name and installs ``flask``
    return [(t, was) for prev, (t, was) in zip([""] + [t for t, _ in pairs], pairs, strict=False)
            if not (t.startswith("-") and t.partition("=")[0] in discard_attached and "=" in t
                    and not (REDIRECT.fullmatch(prev) and prev))]


def _trimmed(word: str, was: str, start: int, end: int) -> tuple[str, str]:
    """``word`` and ``was`` cut at the same indices: a folded comma is no other length than its spelling."""
    return word[start:end], was[start:end]


def _words(
    rest: str, value_options: frozenset[str], raw: str | None = None, keep_options: frozenset[str] = frozenset(),
) -> list[tuple[str, str]]:
    """The words of a command's rest: shell-split (quotes kept whole), without an option's value.

    A word that is only a version number (``30``, ``2.0``) is not a package name, so it is dropped here too.
    A value option itself is retained only if it appears in ``keep_options``.
    ``raw`` is the same text before folding: each word is then a ``(folded, as written)`` pair (#1303).
    """
    words: list[tuple[str, str]] = []
    take_value = skip_target = False
    tokens = _tokens(rest, value_options - keep_options, raw)
    for i, (word, was) in enumerate(tokens):
        if skip_target:  # the file a redirection writes to or reads from is not a package
            skip_target = False
        elif take_value:  # the value of an option is never a package, even a bare number
            take_value = False
        elif REDIRECT.match(word):  # ``>log``, ``2>&1``: one token; ``>`` alone takes the next word too
            skip_target = REDIRECT.fullmatch(word) is not None
        elif word.endswith(",") and (re.match(r"[^@]*[<>=!~]", word)
                                     or own_comma(rest, word, sum(t == word for t, _ in tokens[:i]))):
            # ``'requests>=2.30,' urllib3``: a pip specifier's comma (npm's ``pkg@~1.2,`` is prose); a quoted or
            # escaped comma is its own (``'./local,' flask``, ``./local\\, flask``)
            words.append(_trimmed(word, was, 0, len(word.rstrip(","))))
        elif word.startswith(",") or word.endswith(","):  # ``pip install flask, changes X`` is a sentence
            word, was = _trimmed(word, was, len(word) - len(word.lstrip(",")), len(word.rstrip(",")))
            if word and word not in value_options and not VERSION_ONLY.fullmatch(word):
                words.append((word, was))
            break
        else:
            take_value = word in value_options
            if word in keep_options or (not take_value and not VERSION_ONLY.fullmatch(word)):
                words.append((word, was))
    return words
