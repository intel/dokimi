# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The commit of the dokimi that wrote an artifact (#1531): ``dokimi_commit`` of the run envelope.

An install from a VCS URL records its commit in ``direct_url.json`` (PEP 610), which
:func:`dokimi_commit` reads first. A source checkout has no such record and uses the HEAD of its
checkout (:func:`checkout_commit`). An install from an index (PyPI) has neither: ``None``.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import re
import tomllib
from importlib import metadata
from pathlib import Path

logger = logging.getLogger(__name__)

_COMMIT = re.compile(r"[0-9a-f]{40}")


def is_commit(value: object) -> bool:
    """Whether ``value`` is a 40-digit lower-case hex commit id."""
    return isinstance(value, str) and _COMMIT.fullmatch(value) is not None


def source_root(module_file: str, depth: int) -> Path | None:
    """The directory holding dokimi's ``pyproject.toml`` (``name = "dokimi"``) that a module loads
    from: ``depth`` directories above the one that holds ``module_file`` (1 for a module of the
    package itself, 2 for one of a subpackage); ``None`` for an installed wheel (its package sits in
    site-packages, with no project file)."""
    root = Path(module_file).resolve().parents[depth]
    try:
        name = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["name"]
    except (OSError, KeyError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
    return root if name == "dokimi" else None


def checkout_commit(root: Path | None) -> str | None:
    """The HEAD of the git checkout at ``root`` (from :func:`source_root`); ``None`` for no root, a
    tree that is not a git checkout, or no git. The checkout must track ``root``'s ``pyproject.toml``:
    a source archive extracted under another repository is not owned by it and gives ``None``. The checkout is found from ``root``: a caller's
    ``GIT_DIR`` (or a work tree override) must not select another repository, as in
    external/catalog_git.py."""
    from dokimi import process

    if root is None:
        return None
    env = process.Env.only([k for k in os.environ if k not in process.GIT_REPO_OVERRIDES],
                           {"GIT_TERMINAL_PROMPT": "0"})
    try:
        owned = process.git("ls-files", "--error-unmatch", "--", "pyproject.toml", cwd=root, timeout=5, env=env)
        if not owned.ok:
            return None
        done = process.git("rev-parse", "HEAD", cwd=root, timeout=5, env=env)
    except OSError:
        return None
    sha = done.stdout.strip() if done.ok else ""
    return sha or None


def install_commit() -> str | None:
    """The commit in the installed distribution's PEP 610 record (``vcs_info.commit_id``), or ``None``
    when the install records none: no ``direct_url.json``, a malformed or undecodable one, a ``dir_info``
    (local directory) record, a ``vcs`` other than ``git``, a ``commit_id`` that is not 40 hex digits, no installed distribution, or an
    installed distribution whose package is not the one running (a checkout run in an environment that
    has another dokimi installed)."""
    try:
        dist = metadata.distribution("dokimi")
    except metadata.PackageNotFoundError:
        return None
    if not _installed_here(dist):
        return None
    try:
        text = dist.read_text("direct_url.json")
        record = json.loads(text) if text is not None else None
    except ValueError:  # not JSON, or not UTF-8 (UnicodeDecodeError is a ValueError)
        logger.debug("dokimi's direct_url.json is not readable JSON")
        return None
    vcs = record.get("vcs_info") if isinstance(record, dict) else None
    if not isinstance(vcs, dict) or vcs.get("vcs") != "git":
        return None
    commit = vcs.get("commit_id")
    return commit if is_commit(commit) else None


def _own_checkout_commit() -> str | None:
    """The HEAD of this source checkout when it is a 40-digit id: the envelope's schemas accept no other
    (a ``--object-format=sha256`` checkout has 64 digits, so it names no commit)."""
    sha = checkout_commit(source_root(__file__, 1))
    return sha if is_commit(sha) else None


def _installed_here(dist: metadata.Distribution) -> bool:
    """Whether the installed distribution's ``dokimi`` package is the one this module was imported from
    (not a checkout run with another installation in the environment)."""
    try:
        return Path(str(dist.locate_file("dokimi"))).resolve() == Path(__file__).resolve().parent
    except OSError:
        return False


@functools.lru_cache(maxsize=1)
def dokimi_commit() -> str | None:
    """The commit of the running dokimi: the install record, else the HEAD of its source checkout
    (the one ``novelty`` provenance records as ``git_commit``), else ``None``. No subprocess runs
    when the install record names a commit."""
    return install_commit() or _own_checkout_commit()
