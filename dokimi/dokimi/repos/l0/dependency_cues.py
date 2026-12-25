# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Which code spans the prose of a guidance file calls dependencies (#2089), contract §8.

A line is read as tokens, ``§0``, ``§1``, ... for its code spans. A dependency word applies to a list of them when it
labels it (``deps:``), leads to it (``requires``) or says of it that it is one (``is required``). A negation before a span leaves a claim that would fail ``unresolved``, a table's too.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import TYPE_CHECKING

from .markdown_masks import shown

if TYPE_CHECKING:
    from .core import Scan

_SPAN = re.compile(r"`+[^`]*`+")  # :func:`shown` has blanked each code span a single backtick does not delimit
_LINK = re.compile(r"\]\([^()]*(?:\([^()]*\)[^()]*)*\)|\]\[[^][]*\]")  # a destination and its title, or a reference label
_FILE = re.compile(r"/|\.\w|\\[^\W_]")  # in a word: a path, also with `\`, or a file name; `\_` is a Markdown escape
_PARENS = re.compile(r"\([^()]*\)")
_TOKEN = re.compile(r"§\d*|\w[\w'-]*|[^\s\w]")
_WORD = re.compile(r"[\w./\\-]+")
# a file that may list requirements of its own
_MANIFEST = re.compile(r"(?:\.(?:toml|ya?ml|txt|cfg|ini|json|lock)|(?<![\w.-])(?:setup\.py|meson\.build|Dockerfile|Makefile))$")

_NOUNS = frozenset("dep deps dependency dependencies requirement requirements".split())
_CUES = _NOUNS | {"require", "requires", "required"}
_HEADS = _CUES - {"required"}  # may end a list opener with no colon: ``The build requires``
_JOINS = frozenset(", and or & +".split())
_NEGATIONS = frozenset("not no never without".split())
_PREPOSITIONS = frozenset("for of at in to".split())  # after a noun of a label: ``Requirements for the build:``
_EXAMPLES = frozenset("include includes including such namely".split())  # after a noun and its comma: ``deps, such as``
_BEFORE = frozenset("is are be on upon of include includes including namely at least a an the also both only recent | - – —".split())
# all that may stand between ``is`` and the word it says of a list: ``is used to install dependencies`` names no dependency
_PREDICATE = frozenset(("a an the one of both also only still now always currently strictly and or , "
                        "build runtime run-time build-time test testing dev development python system direct core hard soft optional").split())
_AFTER = frozenset("for to at in on when with from is are as of if by before after during via plus but so and or only also".split())
_LEAD = frozenset("- + . ) x # > the a an both".split())  # what may stand before a list that is the subject of its clause


def lines_of(text: str) -> list[str]:
    """The lines of the prose a guidance file shows, numbered as the scan numbers them.

    Blanked: code blocks, long code spans, autolinks, raw HTML, link titles, reference labels and definitions."""
    return re.split(r"\r\n|\r|\n", shown(text))


def files_named(line: str) -> list[str]:
    """The files ``line`` names, in prose, in a code span or as a link, that may list requirements."""
    paths = (word.replace("\\.", ".").replace("\\", "/") for word in _WORD.findall(line))  # `\.` is an escaped dot
    words = (path.rstrip(".").removeprefix("./") for path in paths)
    return [word for word in words if _MANIFEST.search(word)]


def names_toml_by_backslash(line: str) -> bool:
    """Whether ``line`` names a TOML file of another directory with ``\\``, which gives no ``path`` claim."""
    return any("/" in f and f.endswith(".toml") for word in _WORD.findall(line) if "\\" in word for f in files_named(word))


def _read(line: str, *, asides: bool) -> tuple[list[list[str]], list[str]]:
    """The tokens of each sentence of the prose of ``line``, and the code spans its ``§`` tokens number.

    Link destinations, paths and file names are left out (not the colon after one), and so is what stands in parentheses: with ``asides``, only
    where it holds no code span."""
    spans: list[str] = []

    def numbered(m: re.Match[str]) -> str:
        spans.append(m[0].strip("`").strip())
        return f" §{len(spans) - 1} "

    marked = _LINK.sub("] ", _SPAN.sub(numbered, line.replace("§", " ").replace("\u2019", "'"))).replace("[", " ").replace("]", " ")
    words = " ".join(w if not _FILE.search(w) else ":" if w.rstrip("*_").endswith(":") else "" for w in marked.split())
    words = words.replace("*", "").replace("__", "").replace("(required)", " is required ")
    words = _PARENS.sub(lambda m: m[0] if asides and "§" in m[0] else " ", words)
    return [_TOKEN.findall(sentence) for sentence in re.split(r"[.;!?](?=\s|$)", words)], spans


def _listable(token: str) -> bool:
    return token.startswith("§") or token.lower() in _JOINS


def _lists(tokens: list[str]) -> Iterator[tuple[int, int]]:
    """``(start, end)`` of each list of code spans."""
    start = 0
    while start < len(tokens):
        end = start
        while end < len(tokens) and _listable(tokens[end]):
            end += 1
        if any(t.startswith("§") for t in tokens[start:end]):
            last = end
            while tokens[last - 1].lower() in _JOINS:
                last -= 1
            yield start, last
        start = end + 1


def _cue(token: str) -> str:
    """The dependency word ``token`` is or ends with after a hyphen (``build-deps``), or ``""``."""
    word = token.rsplit("-", 1)[-1].lower()
    return word if word in _CUES else ""


def _denies(tokens: list[str]) -> bool:
    return any(t.lower() in _NEGATIONS or t.lower().endswith("n't") for t in tokens)


def _negated(tokens: list[str], at: int) -> bool:
    """Whether the word at ``at`` is denied: ``does not require``, ``no longer requires``."""
    return _denies(tokens[max(0, at - 2):at])


def _labels(tokens: list[str]) -> Iterator[tuple[int, str]]:
    """``(end, cue)`` for each ``tokens[:end]`` that ends as a dependency label does: the cue, or a noun cue and its ``for ...``."""
    at, cue = -1, ""
    for end in range(len(tokens) + 1):
        if at >= 0 and (end == at + 1 or cue in _NOUNS and tokens[at + 1].lower() in _PREPOSITIONS):
            yield end, cue
        if end < len(tokens) and _cue(tokens[end]):
            at, cue = (-1, "") if _negated(tokens, end) else (end, _cue(tokens[end]))


def _goes_on(right: list[str]) -> bool:
    """Whether what follows a list leaves it the thing named: ``the `pytest` job`` names a job."""
    return not right or not right[0][0].isalpha() or right[0].lower() in _AFTER


def _leads(tokens: list[str], start: int) -> bool:
    """Whether a dependency word leads to the list at ``start``: ``requires at least``, ``dependencies, such as``."""
    at = start - 1
    while at >= 0:
        if tokens[at].lower() in _BEFORE:
            at -= 1
        elif [t.lower() for t in tokens[at - 1:at + 1]] == ["such", "as"]:
            at -= 2
        elif tokens[at] == "," and tokens[at + 1].lower() in _EXAMPLES and _cue(tokens[at - 1]) in _NOUNS:
            at -= 1
        else:
            break
    return at >= 0 and bool(_cue(tokens[at])) and not _negated(tokens, at)


def _is_said_of(tokens: list[str], start: int, end: int) -> bool:
    """Whether the list ``tokens[start:end]`` is the subject of its clause and what follows calls it a dependency or required."""
    at = start - 1
    while at >= 0 and (tokens[at].lower() in _LEAD or tokens[at].isdigit()):
        at -= 1
    if at >= 0 and tokens[at] != ":":
        return False
    words = [w.lower() for w in tokens[end:]]
    found = 0
    if words[:1] in (["is"], ["are"]):
        said = next((i for i, w in enumerate(words[:7]) if w in _NOUNS or w == "required"), None)
        if said is None or set(words[1:said]) - _PREDICATE:
            return False
        found = said
    elif words[:1] != ["required"]:
        return False
    if _goes_on(tokens[end + found + 1:end + found + 2]):
        return True
    # ``a required build dependency``: ``required`` describes the noun, which names nothing else
    noun = next((i for i in range(found + 1, len(words)) if words[i] in _NOUNS), None)
    if words[found] != "required" or noun is None or set(words[found + 1:noun]) - _PREDICATE:
        return False
    return _goes_on(tokens[end + noun + 1:end + noun + 2])


def _numbers(tokens: list[str]) -> Iterator[int]:
    return (int(t[1:]) for t in tokens if t.startswith("§"))


def _applied(line: str) -> set[int]:
    """The numbers of the code spans of ``line``, in the order they stand, that a dependency word of the line applies to."""
    found: set[int] = set()
    for asides in (False, True):  # a label may have an aside (``deps (`pyproject.toml`):``), a list may stand in one
        sentences = _read(line, asides=asides)[0]
        for tokens in sentences:
            label = next((end for end, _ in _labels(tokens) if end < len(tokens) and tokens[end] == ":"), len(tokens))
            for start, end in _lists(tokens):
                if (_goes_on(tokens[end:end + 1]) and (label < start or _leads(tokens, start))) or _is_said_of(tokens, start, end):
                    found.update(_numbers(tokens[start:end]))
    return found


def applied(line: str) -> frozenset[str]:
    """The code spans of ``line``, one of :func:`lines_of`, that a dependency word of the line applies to."""
    spans = _read(line, asides=True)[1]
    return frozenset(spans[i] for i in _applied(line))


def denied(line: str, span: str, *, dependency: bool = False) -> list[bool]:
    """For each place ``span`` stands on ``line``, one of :func:`lines_of`, whether a negation stands before it in its sentence.

    A ``dependency`` the line denies at each place a dependency word applies to it is denied at its other mentions too."""
    sentences, spans = _read(line, asides=True)
    after = {int(t[1:]) for tokens in sentences for at, t in enumerate(tokens) if t.startswith("§") and _denies(tokens[:at])}
    places = [i for i, text in enumerate(spans) if text == span]
    named = _applied(line).intersection(places) if dependency else set()
    return [bool(named) and named <= after or i in after for i in places]


def doubted(scan: Scan, file: str, n: int, span: str, place: int, verdict: tuple[str, str], *, dependency: bool = False) -> tuple[str, str]:
    """``verdict`` of ``span`` where it stands the ``place``-th time (from 0) on line ``n``; a negated ``fail`` is ``unresolved``."""
    status, why = verdict
    if status != "fail":
        return verdict
    flags = denied(scan.cached(f"prose:{file}", lambda: lines_of(scan.text(file)))[n - 1], span, dependency=dependency)
    # a span in hidden text is a claim with no place in the prose: then every place there must be negated
    if not (flags[place] if place < len(flags) else flags and all(flags)):
        return verdict
    return "unresolved", f"{why}; a negation stands before the span, so the line may not say it is there"


def listed(line: str) -> frozenset[str]:
    """The code spans of ``line`` that it names as themselves, so that a label above the line may apply to them."""
    sentences, spans = _read(line, asides=True)
    return frozenset(spans[i] for tokens in sentences for start, end in _lists(tokens) if _goes_on(tokens[end:end + 1])
                     for i in _numbers(tokens[start:end]))


def is_head(line: str) -> bool:
    """Whether ``line``, which opens a list item, labels the items and lines under it as dependencies."""
    tokens = [token for sentence in _read(line, asides=False)[0] for token in sentence]
    while tokens and _listable(tokens[-1]):
        tokens.pop()
    if tokens[-1:] == [":"]:
        return any(end == len(tokens) - 1 for end, _ in _labels(tokens))
    return any(end == len(tokens) and cue in _HEADS for end, cue in _labels(tokens))
