# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Shared base for the doc sources that read files from a local path (``local:``, ``okf:``)."""

import logging
from pathlib import Path
from typing import Iterator, List

from . import MCPClient, MCPConnectionError
from .utils import list_doc_tree


class _FileDocClient(MCPClient):
    """Walk a local doc tree (or one file) and keep the files a source reads.

    The constructor, ``resolve_library_id``, the walk, the size cap and
    ``check_connection`` live here. A subclass sets the suffix set, the id prefix
    and the three flags below, and implements ``get_library_docs`` (reading and
    scoring stay with the source).
    """

    #: Lower-case suffixes, with the dot, of the files this source reads.
    _EXTENSIONS: frozenset = frozenset()
    #: The ``<prefix>:`` of the canonical library id.
    _ID_PREFIX: str = ""
    #: Apply the size cap to a single-file root too (True), or read it whatever its size (False).
    _CAP_SINGLE_FILE: bool = False
    #: Skip a file whose ``stat()`` raises OSError (True), or let the error propagate (False).
    _SKIP_UNSTATABLE: bool = False
    #: ``check_connection`` counts only the files under the size cap (True), or any candidate (False).
    _CONNECTION_COUNTS_CAPPED: bool = False

    def __init__(
        self,
        path: Path,
        encoding: str = "utf-8",
        max_file_size_kb: int = 512,
    ):
        """
        Args:
            path: Root directory (or single file) containing documentation.
            encoding: Text encoding to use when reading files.
            max_file_size_kb: Skip files larger than this (avoids OOM on huge files).
        """
        self.path = Path(path)
        self.encoding = encoding
        self.max_file_size_bytes = max_file_size_kb * 1024

    def resolve_library_id(self, library_name: str) -> str:
        """Return a canonical ID for this source."""
        return f"{self._ID_PREFIX}:{self.path}"

    def check_connection(self) -> bool:
        """Return True if the path exists, can be listed and holds at least one document.

        A directory that cannot be listed gives False and a warning that names it; this never raises for it.
        """
        if not self.path.exists():
            return False
        try:
            if self._CONNECTION_COUNTS_CAPPED:
                return len(self._collect_files()) > 0
            return any(True for _ in self._iter_candidate_files())
        except MCPConnectionError as exc:
            self._logger().warning("%s", exc)
            return False

    # ── internals ──────────────────────────────────────────────────────────

    def _logger(self) -> logging.Logger:
        return logging.getLogger(type(self).__module__)

    def _iter_candidate_files(self) -> Iterator[Path]:
        """Yield the files with a supported suffix: the root itself, or each such file under it."""
        if self.path.is_file():
            if self.path.suffix.lower() in self._EXTENSIONS:
                yield self.path
            return
        for fp in list_doc_tree(type(self).__name__, self.path):
            if fp.is_file() and fp.suffix.lower() in self._EXTENSIONS:
                yield fp

    def _collect_files(self) -> List[Path]:
        """Collect the candidate files under the size cap, sorted for determinism."""
        files = []
        for fp in self._iter_candidate_files():
            if self._within_cap(fp):
                files.append(fp)
        return sorted(files, key=str)

    def _within_cap(self, fp: Path) -> bool:
        if fp == self.path and not self._CAP_SINGLE_FILE:
            return True
        try:
            size = fp.stat().st_size
        except OSError:
            if self._SKIP_UNSTATABLE:
                return False
            raise
        if size > self.max_file_size_bytes:
            self._logger().debug("%s: skipping oversize file %s", type(self).__name__, fp)
            return False
        return True
