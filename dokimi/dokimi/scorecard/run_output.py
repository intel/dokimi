# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""What `eval install` and `release check` read in a run's output: an environment failure, and the `log_tail` a row keeps."""

from __future__ import annotations

import re
from collections.abc import Iterable

from dokimi.harnesses.network_policy import redact as redact_url_credentials

TAIL_LINES = 15
LINE_LIMIT = 500
LINE_CUT = " [line cut at 500 characters]"
WORKSPACE = "<workspace>"
# Keep each one narrow: a match turns a failed step INCONCLUSIVE, which would hide a product's own failure.
NETWORK_OR_DISK_WORDS = (
    r"proxy\s*error",
    r"connecttimeout",
    r"connection refused",
    r"connection timed out",
    r"connection broken",
    r"connection reset",
    r"certificate verify failed",
    r"temporary failure in name resolution",
    r"could not resolve host",
    r"failed to resolve",
    r"network is unreachable",
    r"failed to lookup address information: ",  # uv
    r"failed to connect to [^\n]*\d after \d+ ms: could(?: not|n't) connect to server",  # micromamba, curl
    r"download error \(28\) timeout was reached",  # micromamba
    r"no space left on device",
    r"disk quota exceeded",
    r"http 000",
    r"http 5\d\d",
)
# Apart, since a golden path that fails because the product finds no GPU is the product's failure.
GPU_OR_DOCKER_WORDS = (
    r"(?:missing|no) (?:available |required )?(?:gpu|docker)",
    r"no cuda-capable device",
    r"cannot connect to the docker daemon",
    r"(?:gpu|docker) (?:is )?not available",
)
NETWORK_OR_DISK_ERROR = re.compile("|".join(NETWORK_OR_DISK_WORDS), re.I)
GPU_OR_DOCKER_ERROR = re.compile("|".join(GPU_OR_DOCKER_WORDS), re.I)
# What an install or retirement step is judged by.
ENVIRONMENT_ERROR = re.compile("|".join(NETWORK_OR_DISK_WORDS + GPU_OR_DOCKER_WORDS), re.I)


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
