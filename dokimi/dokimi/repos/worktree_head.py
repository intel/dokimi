# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The commit a working tree is at and whether it has changes (#1877, §8 of docs/repo-evaluation-contract.md)."""

from __future__ import annotations

import re
from functools import cached_property
from pathlib import Path

from dokimi import process

_COMMIT_RE = re.compile(r"[0-9a-f]{40}")
_GIT_TIMEOUT_S = 60  # mutation-ok[bump-int]: the exact bound is no behaviour a test can pin


def _git(root: Path, *args: str) -> process.Completed:
    # core.fsmonitor=false: a repository's own config must not run a command when it is read.
    return process.git("-c", "core.fsmonitor=false", "-C", str(root), *args, timeout=_GIT_TIMEOUT_S,
                       env=process.git_env_unpinned())


def read_head(root: Path) -> tuple[str | None, bool | None]:
    """``(head, dirty)`` of the git working tree whose top level is ``root``: the 40-hex commit ``HEAD`` names, and
    whether ``git status`` lists a tracked file that differs from it or an untracked file that is not ignored.
    ``(None, None)`` for a directory that is no top level of a working tree (a subdirectory takes no parent's ``HEAD``)
    and when git is missing, fails or times out: it never raises."""
    try:
        top = _git(root, "rev-parse", "--show-toplevel")
        # mutation-ok[drop-clause]: a failed call prints nothing, so the read of HEAD below fails too
        if top.returncode != 0 or Path(top.stdout.strip()).resolve() != root.resolve():
            return None, None
        head = _git(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
        status = _git(root, "status", "--porcelain", "--untracked-files=normal")
    except (OSError, ValueError):
        return None, None
    commit = head.stdout.strip()  # an unborn HEAD fails and prints nothing, which the pattern refuses
    if status.returncode != 0 or not _COMMIT_RE.fullmatch(commit):  # a timeout is a non-zero code
        return None, None
    return commit, bool(status.stdout.strip())


class HeadState:
    """The ``head`` and ``dirty`` of a working tree with a ``root``, read once on first use: a tree opened only to list
    files (``guidance_history``) spawns no git here."""

    root: Path

    @cached_property
    def _git_state(self) -> tuple[str | None, bool | None]:
        return read_head(self.root)

    @property
    def head(self) -> str | None:
        return self._git_state[0]

    @property
    def dirty(self) -> bool | None:
        return self._git_state[1]
