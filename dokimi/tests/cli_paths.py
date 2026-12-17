# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Command paths shared by CLI tests."""

from __future__ import annotations

STANDALONE_JSON_LEAVES = {("context", "trace")}  # Both output formats are defined in docs/context-window.md.

def novelty_argv(sub: str) -> list[str]:
    """`content novelty <sub>`, `content shorten` or `skill routing` for the commands that moved."""
    if sub == "shorten":
        return ["content", "shorten"]
    if sub == "routing":
        return ["skill", "routing"]
    return ["content", "novelty", sub]


def artifact_flag(sub: str, ref: str) -> list[str]:
    """The skill argument of `novelty_argv(sub)`: `--artifact REF`, or REF itself for `skill routing`."""
    return [ref] if sub == "routing" else ["--artifact", ref]
