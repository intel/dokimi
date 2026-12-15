# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The commit a working tree is at and whether it has changes (#1877, §8 of docs/repo-evaluation-contract.md)."""

from __future__ import annotations

import os
import re
import weakref
from pathlib import Path

from dokimi import process
from dokimi.repos.source import WorkTree

_COMMIT_RE = re.compile(r"[0-9a-f]{40}")
_GIT_TIMEOUT_S = 60  # mutation-ok[bump-int]: the exact bound is no behaviour a test can pin
# A protocol.<name>.allow of the checkout outranks protocol.allow, so each transport a remote URL can name is set itself.
_TRANSPORTS = ("ext", "ssh", "file", "git", "http", "https", "ftp", "ftps")
_NO_TRANSPORT = tuple(arg for name in ("allow", *(f"{t}.allow" for t in _TRANSPORTS)) for arg in ("-c", f"protocol.{name}=never"))


def _git(root: Path, *args: str, stdin: bytes | None = None) -> process.Completed:
    # No fsmonitor, hook or transport of the checkout runs when it is read: status would refresh the index (post-index-change)
    # and a promised object would be fetched over core.sshCommand or ext::. No optional lock: the index stays as it is.
    return process.git("--no-optional-locks", "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}", *_NO_TRANSPORT,
                       "-C", str(root), *args, timeout=_GIT_TIMEOUT_S, input=stdin, env=process.git_env_unpinned())


def _filters_run(root: Path) -> bool:
    """Whether a tracked path has a ``filter`` attribute that names a configured driver: ``git status`` runs its
    ``clean`` or ``process`` command on that file. A driver in the user's or the system's config that no attribute names
    (``git lfs install``) runs on nothing."""
    config = _git(root, "config", "--includes", "--name-only", "--get-regexp", r"^filter\..*\.(clean|smudge|process)$")
    if config.returncode == 1:  # no key matches
        return False  # mutation-ok[return-none]: the caller tests the result for truth only, so None and False agree
    if config.returncode != 0:
        return True
    drivers = {key[len(b"filter."):key.rindex(b".")] for key in config.stdout_bytes.split(b"\n") if key}
    staged = _git(root, "ls-files", "-z")
    attrs = _git(root, "check-attr", "-z", "--stdin", "filter", stdin=staged.stdout_bytes)
    if staged.returncode != 0 or attrs.returncode != 0:
        return True
    fields = attrs.stdout_bytes.split(b"\0")  # path, attribute, value for each path
    return any(value in drivers for value in fields[2::3])


def _safe_to_inspect(root: Path) -> bool:
    """Whether ``git status`` can run no code of the checkout: no tracked path names a configured content filter and
    no submodule is tracked (its own config and filters would be read too). Anything git does not answer is unsafe."""
    if _filters_run(root):
        return False  # mutation-ok[return-none]: the caller tests the result for truth only, so None and False agree
    staged = _git(root, "ls-files", "-z", "--stage")
    return staged.returncode == 0 and not any(entry.startswith(b"160000 ") for entry in staged.stdout_bytes.split(b"\0"))


def read_head(root: Path) -> tuple[str | None, bool | None]:
    """``(head, dirty)`` of the git working tree whose top level is ``root``: the 40-hex commit ``HEAD`` names, and
    whether ``git status`` lists a tracked file that differs from it or an untracked file that is not ignored.
    ``(None, None)`` for a directory that is no top level of a working tree (a subdirectory takes no parent's ``HEAD``),
    for a checkout where a tracked path names a configured content filter or that tracks a submodule (``git status``
    would run its code), for a repository whose object names are not 40 hex (SHA-256), and when git is missing, fails
    or times out: it never raises."""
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


_READ: weakref.WeakKeyDictionary[WorkTree, tuple[str | None, bool | None]] = weakref.WeakKeyDictionary()


def head_of(tree: object) -> tuple[str | None, bool | None]:
    """``(head, dirty)`` of a :class:`WorkTree`, read once on first use and kept: a tree opened only to list files
    (``guidance_history``) spawns no git here. ``(None, None)`` for a commit (``sha`` names it) and any other tree."""
    if not isinstance(tree, WorkTree):
        return None, None
    if tree not in _READ:
        _READ[tree] = read_head(tree.root)
    return _READ[tree]
