# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The typographic dashes of the package names an install check reports (#1298)."""

from __future__ import annotations

import re


def _after_option(words: list[re.Match[str]], k: int, value_options: frozenset[str]) -> bool:
    """Whether word ``k`` follows an option word of ``value_options``: that option's value, not a package."""
    return k > 0 and words[k - 1].group() in value_options


def _pinned_after(rest: str) -> bool:
    """Whether the text after a package name pins a version (``@1.2``, ``==1``): that operand is not unpinned."""
    return re.match(r"(?:\[[^\]]*\])?(?:@[~^v=]*\d|===?|~=)", rest) is not None


def own_dashes(
    labels: list[str], folded: str, written: str, value_options_of: dict[str, frozenset[str]]
) -> list[str]:
    """``labels`` with each typographic dash of a package name as written: ``foo–bar`` and ``foo-bar`` are two
    packages, though the fold reads both with a hyphen (#1298). ``folded`` and ``written`` are the same words in
    the folded and the original text, of one length. A name is looked for, in any case (pip lowercases it), as a
    word or after ``=`` or a quote (``--package=foo-bar``), and may be followed by a tag, extras or a
    specifier (``foo-bar@latest``, ``foo-bar[x]``); a URL that holds it is passed over."""
    out: list[str] = []
    words = list(re.finditer(r"\S+", folded))
    nxt = 0
    for label in labels:
        command, _, name = label.partition(" ")
        options = value_options_of.get(command, frozenset())
        found: list[tuple[int, int, bool]] = []  # (word index, start of the name, pinned) of each word that holds the name
        pattern = re.compile(re.escape(name) + r"(?![\w.-])", re.IGNORECASE) if name else None
        for k in range(nxt, len(words)):
            text = words[k].group()
            for m in pattern.finditer(text) if pattern else ():
                if text[: m.start()].lstrip("'\"").rstrip("=") in ("", "--package", "-p"):
                    found.append((k, words[k].start() + m.start(), _pinned_after(text[m.end():])))
                    break
        # a pinned operand is not the unpinned one; a word right after a value option is that option's value (``--target foo-bar``): the operand is taken first
        found.sort(key=lambda f: (f[2], _after_option(words, f[0], options)))
        if found:
            k, start, _ = found[0]
            nxt = k + 1
            spelled = "".join(w if f == "-" else f for f, w in zip(name, written[start : start + len(name)], strict=True))
            label = f"{command} {spelled}"
        out.append(label)
    return out
