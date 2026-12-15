# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The errors of :mod:`dokimi.repos.source`, apart so that :mod:`dokimi.repos.links` can raise them."""

from __future__ import annotations

import os
from pathlib import Path


class SourceError(ValueError):
    """Raised for an unusable source spec or a git operation that failed."""


class GitNotFoundError(SourceError):
    """``git`` could not be started because no such program is on ``PATH`` (#1953)."""


def no_git_work_tree(root: Path) -> bool:
    """False for a ``root`` with no ``.git`` in it or above it, which is no working tree; with one, a
    :class:`SourceArgumentError`, since a walk would read the files git ignores (#1953)."""
    if any(os.path.lexists(d / ".git") for d in (root, *root.parents)):
        raise SourceArgumentError(f"{root} is inside a git working tree but git was not found on PATH")
    return False


class _NoSuchPath(SourceError):
    """A path walks up out of a directory the tree does not have, which a checkout answers with ENOENT."""


class SourceArgumentError(SourceError):
    """A source or a path that is wrong as given or as laid out: a local path that is not the repository
    root, a path that leaves the tree, a link that goes nowhere. No git operation failed, so a caller
    reports it as a usage error; a SourceError that is not this one is a failed clone, fetch or `git show`."""


class LinkLoopError(SourceArgumentError):
    """A path whose links loop, or take more than 40 hops (ELOOP); `repo budget` names it as such (#1331)."""


class LinkToDirectoryError(SourceArgumentError):
    """A path that is a link to a directory where a file is wanted; `repo budget` names it as such (#1331)."""
