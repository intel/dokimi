# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The inputs ``eval tasks generate --from replay|prs|history`` share: the source and the prompt file."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from dokimi.files import InputError, refuse_device


def task_source(args: argparse.Namespace):
    """``parse_source`` for replay, prs and history, where a local source that cannot be read is exit 2, pinned or not."""
    from dokimi.repos import RepoSource, SourceError

    from ._shared import parse_source

    try:
        RepoSource.parse(args.source)
    except SourceError:
        pass  # parse_source says it
    except OSError as exc:  # Path.is_dir raises PermissionError on Python 3.11-3.13
        raise InputError(str(exc)) from exc
    source = parse_source(args)
    if not source.remote and os.name != "nt" and not os.access(source.location, os.X_OK):
        raise InputError(f"{source.location!r} is a directory that cannot be searched (no execute permission)")
    return source


def read_prompt_file(path: str | None, default: str) -> str:
    """The stripped text of ``--prompt-file``, or ``default`` without one; a file that cannot be used is exit 2.

    A device is refused before it is read; a pipe passes, as for the readers of :mod:`dokimi.files`.
    """
    if not path:
        return default
    refuse_device(path, "--prompt-file")
    try:
        text = Path(path).read_text(encoding="utf-8").strip()
    except UnicodeDecodeError as exc:
        raise InputError(f"the prompt file {path} is not UTF-8 text: {exc}") from exc
    except OSError as exc:
        raise InputError(f"cannot read the prompt file {path}: {exc.strerror or exc}") from exc
    if not text:
        raise InputError(f"the prompt file {path} is empty")
    return text
