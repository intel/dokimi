# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A directory a process that is not root cannot list, for the tests of the readers that must refuse one."""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import pytest


@contextmanager
def unlistable(path: Path) -> Iterator[None]:
    """``path`` at mode 111 for the block; the test is skipped when this process can still list it (root)."""
    path.chmod(0o111)
    try:
        try:
            os.listdir(path)
        except PermissionError:
            yield
        else:
            pytest.skip("this process lists a mode 111 directory (root)")
    finally:
        path.chmod(0o700)


@contextmanager
def unsearchable(path: Path) -> Iterator[None]:
    """``path`` at mode 000 for the block, so what is under it cannot be looked up; skipped when this process can (root)."""
    path.chmod(0)
    try:
        try:
            os.lstat(path / "x")
        except PermissionError:
            yield
        except FileNotFoundError:
            pytest.skip("this process searches a mode 000 directory (root)")
    finally:
        path.chmod(0o700)
