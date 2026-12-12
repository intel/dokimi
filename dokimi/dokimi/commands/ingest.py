# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Materialize Markdown from other document formats: ``data import docling`` (#94 M2)."""

from __future__ import annotations

import argparse
import os
import stat
import sys
from pathlib import Path
from dokimi.exit_codes import EXIT_USAGE
from dokimi.files import InputError


def cmd_ingest_docling(args: argparse.Namespace) -> None:
    """Convert PDF/Office/HTML/scans under --input to benchmark-ready Markdown."""
    from dokimi.ingest.docling_loader import (
        discover_documents,
        docling_available,
        materialize_markdown,
    )

    source = Path(args.input)
    try:  # stat, not exists(): a parent that cannot be searched raises, and is a refusal, not a crash
        mode = source.stat().st_mode
    except (FileNotFoundError, NotADirectoryError):  # a dangling link too
        raise InputError(f"--input {source}: no such file or directory") from None
    except PermissionError:
        raise InputError(f"--input {source}: permission denied") from None
    except OSError as exc:  # a symlink loop, a name too long
        raise InputError(f"--input {source}: {exc.strerror or exc}") from exc
    if not os.access(source, os.R_OK | (os.X_OK if stat.S_ISDIR(mode) else 0)):
        raise InputError(f"--input {source}: permission denied")
    docs = discover_documents(source, recursive=not args.no_recursive)
    if not docs:  # an input with nothing to read is a bad invocation, as an empty input file is (docs/quickstart.md)
        raise InputError(f"--input {source}: no supported documents (see docs/ingestion-docling.md)")

    if not docling_available():
        print(
            "Docling is not installed. Install it with: pip install 'dokimi[ocr]'",
            file=sys.stderr,
        )
        sys.exit(EXIT_USAGE)

    print(f"Converting {len(docs)} document(s) → {args.out_dir}")
    try:
        written = materialize_markdown(docs, Path(args.out_dir))
    except OSError as exc:  # --out-dir is a file or unwritable, or a source cannot be read
        raise InputError(f"ingest into {args.out_dir} failed: {exc}") from exc  # 2 as cli.main's other input errors
    for path in written:
        print(f"  ✓ {path}")
    print(f"✅ Materialized {len(written)} Markdown file(s)")


def add_docling(import_sub) -> None:
    """Add `data import docling` (#94 M2: it was `ingest docling`)."""
    docling_p = import_sub.add_parser(
        "docling", help="Convert PDF/Office/HTML/scans to Markdown via Docling (ocr extra)"
    )
    docling_p.add_argument("--input", required=True, help="Document file or directory")
    docling_p.add_argument("--out-dir", required=True, help="Output directory for .md files")
    docling_p.add_argument("--no-recursive", action="store_true",
                           help="Do not recurse into subdirectories")
    docling_p.set_defaults(func=cmd_ingest_docling)
