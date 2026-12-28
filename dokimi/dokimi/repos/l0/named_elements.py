# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The claims of the configuration elements a code span names, read after the path claims of its line (contract §8)."""

from __future__ import annotations

from itertools import takewhile
from typing import TYPE_CHECKING

from . import dependency_claims, toml_tables

if TYPE_CHECKING:
    from .core import Scan
    from .markdown import Pieces


def check(scan: Scan, file: str, pieces: Pieces, bases: list[str]) -> None:
    """Add the named-element claims of ``file``, whose own claims are the last of the scan; ``bases`` are its directory and those above."""
    claims = list(takewhile(lambda c: c.file == file, reversed(scan.claims)))[::-1]
    toml_tables.check(scan, file, pieces, bases, claims)
    dependency_claims.check(scan, file, pieces, claims)
