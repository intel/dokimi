# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Errors shared by the repos modules; a leaf, so any of them can import it."""

from __future__ import annotations


class PrepError(RuntimeError):
    """A workspace could not be prepared (a patch does not apply, a base is missing, ...)."""


class TaskPathEscapeError(PrepError):
    """A task file resolves outside the exported evaluation tree."""


class CodeIndexError(ValueError):
    """A SCIP code index cannot be read: empty, truncated, garbled, or not an index at all."""
