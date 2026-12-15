# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The cache flags of `eval check` and `repo run`: their usage errors (exit 2), checked before the source is opened
or the image is built (#826)."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import TYPE_CHECKING

from dokimi.files import InputError

if TYPE_CHECKING:
    from dokimi.repos.manifest import RepoManifest


def _pair(text: str) -> tuple[str, str]:
    name, sep, path = text.partition("=")
    if not sep or not name or not path:
        raise ValueError(f"--cache takes NAME=DIR, got {text!r}")
    return name, path


def _check_cache_flags(args: argparse.Namespace) -> None:
    """Refuse a ``--cache-root`` or a ``--cache NAME=DIR`` path no cache directory can be made in (exit 2) (#826).

    They need no manifest, so they are checked before the source is opened (a remote one is cloned or fetched).
    A ``--cache`` that is not ``NAME=DIR`` is left to ``_context``.
    """
    from dokimi.commands.cache_dir import CACHE_USE, resolved_cache_dir

    if args.cache_root:
        resolved_cache_dir(args.cache_root, CACHE_USE, label="--cache-root")
    for name, sep, path in (c.partition("=") for c in args.cache or ()):
        if name and sep and path:
            resolved_cache_dir(path, CACHE_USE, label=f"--cache {name}")


def _check_cache_paths(args: argparse.Namespace, manifest: RepoManifest) -> None:
    """Refuse a cache under the root no cache directory can be made in (usage error, exit 2) (#826).

    Each cache with no ``--cache`` is checked under ``--cache-root``, or else under the default root ``_context``
    uses. Checked before the image build: ``_context`` makes each cache directory after it. A ``--cache`` naming
    no cache of the manifest is a usage error too.
    """
    from dokimi.commands.cache_dir import CACHE_USE, resolved_cache_dir
    from dokimi.repos.source import default_cache_dir

    def check(path: str, label: str) -> None:  # the resolved path, as `_context` makes it
        resolved_cache_dir(path, CACHE_USE, label=label)

    overrides = dict(_pair(c) for c in args.cache or ())
    names = [c.name for c in manifest.image.caches] if manifest.image is not None else []
    unknown = sorted(set(overrides) - set(names))
    if unknown:
        raise InputError(f"--cache names no cache of the manifest: {', '.join(unknown)}")
    for name in names:  # the root and the overrides are checked by `_check_cache_flags`
        if name in overrides:
            continue
        if args.cache_root:
            check(str(Path(args.cache_root) / name), "--cache-root")
        else:  # the default root `_context` uses, below $DOKIMI_REPO_CACHE when it is set
            env = " (from $DOKIMI_REPO_CACHE)" if os.environ.get("DOKIMI_REPO_CACHE") else ""
            check(str(default_cache_dir().parent / "caches" / manifest.id / name), f"the build cache root{env}")

