# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Extract command text from JSON without interpreting negative assertion patterns as installs."""

from __future__ import annotations

import json


def _cut_sentences(item: str) -> str:
    """``item`` with a newline for each ``,``, ``.``, ``!`` or ``?`` that ends a word and is outside quotes: a comma
    in a quoted requirement (``'a>=2, <3'``) does not end the command. A quote opens after whitespace or ``=``
    only, so the apostrophe of ``isn't`` opens none."""
    out: list[str] = []
    quote = ""
    for i, c in enumerate(item):
        if quote:
            quote = "" if c == quote else quote
        elif c in "'\"" and (i == 0 or item[i - 1] in " \t\n="):
            quote = c
        elif (c in ",.!?" and i > 0 and not item[i - 1].isspace() and item[i + 1:i + 2] in ("", " ", "\t", "\n", "\r")
              and not (c == "." and item[i - 1] in "./")):  # the dot of a path (``..``, ``../..``) ends nothing
            c = "\n"
        out.append(c)
    return "".join(out)


def _skip_negative_patterns(obj: dict[str, object]) -> dict[str, object]:
    """A pattern an assertion forbids is comparison data. Keep its other fields available to the scan."""
    assertions = obj.get("assertions")
    if isinstance(assertions, list):
        for assertion in assertions:
            if (isinstance(assertion, dict) and assertion.get("type") == "not_contains_pattern"
                    and isinstance(assertion.get("pattern"), str)):
                assertion["pattern"] = ""
    return obj


def json_command_text(text: str, block_end: str) -> str:
    """The strings of a JSON file, one per line, each cut where a sentence ends (``, `` or ``. ``): the commands
    in them end there, so a sentence after ``pip install pkg,`` is not read as packages (#969). Text that is not
    JSON is returned as it is."""
    try:
        data = json.loads(text, object_hook=_skip_negative_patterns)
    except (ValueError, RecursionError):  # a file nested deeper than the parser's limit is read as text
        return text
    lines: list[str] = []
    stack = [data]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            lines += [_cut_sentences(item), block_end]  # a quote one string opens never closes in the next
        elif isinstance(item, dict):
            stack += [*item.values(), *item.keys()]
        elif isinstance(item, list):
            stack += item
    return "\n".join(reversed(lines))
