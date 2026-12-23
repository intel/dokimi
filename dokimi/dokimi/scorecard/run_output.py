# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The end of a run's output, as `eval install` and `release check` keep it in a row's `log_tail`."""

from __future__ import annotations

from collections.abc import Iterable

from dokimi.harnesses.network_policy import redact as redact_url_credentials

TAIL_LINES = 15
LINE_LIMIT = 500
LINE_CUT = " [line cut at 500 characters]"
WORKSPACE = "<workspace>"


def joined(*streams: str) -> str:
    """The captured ``streams`` one after another, a newline between two that would otherwise share a line."""
    text = ""
    for stream in streams:
        if text and stream and not text.endswith("\n"):
            text += "\n"
        text += stream
    return text


def log_tail(text: str, lines: int = TAIL_LINES, *, workspaces: Iterable[str] = ()) -> str:
    """The last ``lines`` lines of ``text``, split as `str.splitlines` does, URL credentials redacted.

    Each line keeps its first `LINE_LIMIT` characters and ends with `LINE_CUT` when it was longer;
    each path of ``workspaces`` reads `WORKSPACE`, the longest replaced first."""
    for path in sorted({path for path in workspaces if path}, key=len, reverse=True):
        text = text.replace(path, WORKSPACE)
    kept = redact_url_credentials("\n".join(text.strip().splitlines()[-lines:]))
    return "\n".join(line[:LINE_LIMIT] + LINE_CUT if len(line) > LINE_LIMIT else line for line in kept.split("\n"))
