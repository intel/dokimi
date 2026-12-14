# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The commit a working tree is at and whether it has changes (#1877, §8 of docs/repo-evaluation-contract.md)."""

from __future__ import annotations

import os
import re
from functools import cached_property
from pathlib import Path

from dokimi import process

_COMMIT_RE = re.compile(r"[0-9a-f]{40}")
_GIT_TIMEOUT_S = 60  # mutation-ok[bump-int]: the exact bound is no behaviour a test can pin


def _git(root: Path, *args: str) -> process.Completed:
    # No fsmonitor, hook or transport of the checkout runs when it is read: status refreshes the index (post-index-change),
    # and protocol.allow=never stops a promised object being fetched over core.sshCommand or ext::.
    return process.git("-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}", "-c", "protocol.allow=never",
                       "-C", str(root), *args, timeout=_GIT_TIMEOUT_S, env=process.git_env_unpinned())


def _safe_to_inspect(root: Path) -> bool:
    """Whether ``git status`` can run no code of the checkout: no content filter (``filter.<name>.clean``/``process``
    run on a tracked file a ``.gitattributes`` rule names) is configured and no submodule is tracked (its own config
    and filters would be read too). Anything git does not answer is unsafe."""
    filters = _git(root, "config", "--includes", "--name-only", "--get-regexp", r"^filter\..*\.(clean|smudge|process)$")
    if filters.returncode != 1:  # 0: a filter is configured; other: git failed
        return False  # mutation-ok[return-none]: the caller tests the result for truth only, so None and False agree
    staged = _git(root, "ls-files", "-z", "--stage")
    return staged.returncode == 0 and not any(entry.startswith(b"160000 ") for entry in staged.stdout_bytes.split(b"\0"))


def read_head(root: Path) -> tuple[str | None, bool | None]:
    """``(head, dirty)`` of the git working tree whose top level is ``root``: the 40-hex commit ``HEAD`` names, and
    whether ``git status`` lists a tracked file that differs from it or an untracked file that is not ignored.
    ``(None, None)`` for a directory that is no top level of a working tree (a subdirectory takes no parent's ``HEAD``),
    for a checkout that configures a content filter or tracks a submodule (``git status`` would run its code), and when
    git is missing, fails or times out: it never raises."""
    try:
        top = _git(root, "rev-parse", "--show-toplevel")
        # mutation-ok[drop-clause]: a failed call prints nothing, so the read of HEAD below fails too
        if top.returncode != 0 or Path(top.stdout.removesuffix("\n")).resolve() != root.resolve():
            return None, None
        if not _safe_to_inspect(root):
            return None, None
        head = _git(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
        status = _git(root, "status", "--porcelain", "--untracked-files=normal")
    except (OSError, ValueError):
        return None, None
    commit = head.stdout.removesuffix("\n")  # an unborn HEAD fails and prints nothing, which the pattern refuses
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
