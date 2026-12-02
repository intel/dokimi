# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The shell words of an install command's arguments, each with its spelling as written (#1303)."""

from __future__ import annotations

import re
import shlex

VERSION_ONLY = re.compile(r"v?\d[\d.]*")
REDIRECT = re.compile(r"(?:\d|&)?(?:>>?|<)")  # a redirection operator, with its file descriptor

PRIVATE_USE = 0xE000  # 6400 code points from here: one per character of a command's rest
SHELL_SPECIAL = frozenset(" \t\r\n'\"\\();<>|&")  # what the shell lexer reads as a separator, quote or escape


def _tokens(rest: str, value_options: frozenset[str], raw: str | None = None) -> list[tuple[str, str]]:
    """``(token, as written)`` for each shell token of ``rest``, without an attached option value (``--target=build,``:
    its comma is the value's). ``raw`` is ``rest`` before folding, of the same length: each character the lexer keeps
    in a word is tracked to its place in ``raw``, so a quote, an escape or a separator that folding made does not
    shift the words (#1303). Without ``raw`` the word is its own spelling."""
    tracked = raw is not None and len(raw) == len(rest) <= 0xF8FF - PRIVATE_USE
    # a private-use character of the text is encoded like any other, so it never reads as a placeholder
    text = "".join(c if c in SHELL_SPECIAL else chr(PRIVATE_USE + i) for i, c in enumerate(rest)) if tracked else rest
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

    def spelled(token: str, source: str) -> str:
        return "".join(source[ord(c) - PRIVATE_USE] if PRIVATE_USE <= ord(c) <= 0xF8FF else c for c in token)

    pairs = [(spelled(t, rest), spelled(t, raw or "")) for t in tokens] if tracked else [(t, t) for t in tokens]
    # a redirect's target stays: ``>--target=build flask`` writes a file of that name and installs ``flask``
    return [(t, was) for prev, (t, was) in zip([""] + [t for t, _ in pairs], pairs, strict=False)
            if not (t.startswith("-") and t.split("=")[0] in value_options and "=" in t
                    and not (REDIRECT.fullmatch(prev) and prev))]


def _words(rest: str, value_options: frozenset[str], raw: str | None = None) -> list[tuple[str, str]]:
    """The words of a command's rest: shell-split (quotes kept whole), without an option's value.

    A word that is only a version number (``30``, ``2.0``) is not a package name, so it is dropped here too.
    ``raw`` is the same text before folding: each word is then a ``(folded, as written)`` pair (#1303).
    """
    words: list[tuple[str, str]] = []
    take_value = skip_target = False
    for word, was in _tokens(rest, value_options, raw):
        if skip_target:  # the file a redirection writes to or reads from is not a package
            skip_target = False
        elif take_value:  # the value of an option is never a package, even a bare number
            take_value = False
        elif REDIRECT.match(word):  # ``>log``, ``2>&1``: one token; ``>`` alone takes the next word too
            skip_target = REDIRECT.fullmatch(word) is not None
        elif word.endswith(",") and re.match(r"[^@]*[<>=!~]", word):  # ``'requests>=2.30,' urllib3``: a pip specifier's comma (npm's ``pkg@~1.2,`` is prose)
            words.append((word.rstrip(","), was.rstrip(",")))
        elif word.startswith(",") or word.endswith(","):  # ``pip install flask, changes X`` is a sentence
            word, was = word.strip(","), was.strip(",")
            if word and word not in value_options and not VERSION_ONLY.fullmatch(word):
                words.append((word, was))
            break
        elif word in value_options:
            take_value = True
        elif not VERSION_ONLY.fullmatch(word):
            words.append((word, was))
    return words
