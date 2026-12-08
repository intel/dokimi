# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The files pytest collects with its default settings, for the detection of the pytest adapter (contract §8)."""

from __future__ import annotations

import fnmatch
import posixpath
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # mutation-ok[negate-condition]: type-only name; annotations are strings under `from __future__ import annotations`
    from .core import Scan

# the file names pytest collects with no `python_files` setting
DEFAULT_TEST_FILES = ("test_*.py", "*_test.py")


def has_test_file(scan: Scan) -> bool:
    """A tracked file (not a directory, nor a link to one) that pytest collects by default: ``test_*.py`` or ``*_test.py``."""
    return any(
        fnmatch.fnmatchcase(posixpath.basename(f), pat) and scan.is_file(f)
        for f in scan.file_set
        for pat in DEFAULT_TEST_FILES
    )
