# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``-z`` git reader the check scripts share: one ``git`` call, its NUL-separated fields."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


def git_z(*args: str, cwd: Path) -> list[str]:
    """The NUL-separated fields of a ``-z`` listing, each read with ``os.fsdecode``: a path
    holding a CR or a byte that is not UTF-8 comes back as the name of the file."""
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, check=False)
    if result.returncode:
        raise subprocess.CalledProcessError(result.returncode, result.args,
                                            stderr=result.stderr.decode("utf-8", errors="replace"))
    return [os.fsdecode(field) for field in result.stdout.split(b"\0")]
