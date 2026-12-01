# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The shape of a path claim and its brace alternatives: ``src/a.{h,cpp}`` names ``src/a.h`` and ``src/a.cpp``, each judged on its own."""

from __future__ import annotations

import re

_EXT = (r"h|hh|hpp|hxx|c|cc|cpp|cxx|cu|i|py|pyx|pxd|pyi|bzl|bazel|md|rst|txt|yml|yaml|json|toml|cfg|ini|"
        r"mk|cmake|in|sh|bat|ps1|ver|js|ts|go|rs|java")
# A comma is a path character only inside a closed brace (`gone.{h,cpp}`; `a,b/c` is prose); the atomic group
# stops a `{` that opens no brace from also reading as a plain character, which keeps a match linear.
PATHLIKE = re.compile(
    rf"^(?:\.{{0,2}}/)?(?:[\w.@\-*<>}}]|(?>\{{(?:[\w.@\-*,]*+\}})?))+(?:/[\w.@\-*<>{{}},]*)+$"
    rf"|^(?:[\w\-*.]|\{{[\w\-*.]*,[\w\-*.,]*\}})+\.(?:(?:{_EXT})|\{{(?:{_EXT})(?:,(?:{_EXT}))*\}})$")
MAX_ALTERNATIVES = 16  # in total; a span with more is judged with each brace read as ``*``
_COMMA_BRACE = re.compile(r"\{([^{}]*,[^{}]*)\}")  # a brace with a comma and no brace inside; ``{name}`` is a template


def expand(path: str) -> list[str] | None:
    """The alternatives ``path`` spells with its comma braces (innermost first, left to right), or ``None``.

    ``None`` when ``path`` has no comma brace, or would have more than :data:`MAX_ALTERNATIVES` alternatives.
    """
    if not _COMMA_BRACE.search(path):
        return None
    done: list[str] = []
    todo = [path]
    while todo:
        cur = todo.pop(0)
        m = _COMMA_BRACE.search(cur)
        if m is None:
            done.append(cur)
            continue
        todo[:0] = [cur[:m.start()] + alt + cur[m.end():] for alt in m.group(1).split(",")]
        if len(done) + len(todo) > MAX_ALTERNATIVES:
            return None
    return list(dict.fromkeys(done))


def combine(verdicts: list[tuple[str, str, str]]) -> tuple[str, str]:
    """One verdict for alternatives' ``(alternative, status, why)``.

    Every ``ok*`` gives the first one's status and reason. Otherwise the worst: the first ``fail``, else the first
    that is not ``ok*``, with the alternative that failed named in the reason.
    """
    bad = [v for v in verdicts if not v[1].startswith("ok")]
    if not bad:
        return verdicts[0][1], verdicts[0][2]
    alt, status, why = next((v for v in bad if v[1] == "fail"), bad[0])
    return status, f"{alt}: {why}"
