# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The command line and baseline file the per-file ratchets in ``scripts/`` share.

A ratchet keeps a JSON baseline of per-file counts that may only shrink: ``--update`` lowers or drops
entries and never raises one, and the check fails when a file's count is above its baseline.
"""
from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path


def ratchet_main(
    baseline_name: str,
    scan: Callable[[Path], Mapping[str, Sequence]],
    report: Callable[[str, Sequence, int, int], None],
    argv: list[str] | None = None,
) -> int:
    """Run one per-file ratchet: ``scan(root)`` gives ``{file: hits}``; ``report(file, hits, count, baseline)``
    prints one finding."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--baseline", type=Path, default=Path(__file__).with_name(baseline_name))
    ap.add_argument("--update", action="store_true")
    args = ap.parse_args(argv)
    found = scan(args.root)
    base: dict[str, int] = json.loads(args.baseline.read_text()) if args.baseline.exists() else {}
    if args.update:
        new = {f: (min(len(v), base[f]) if f in base else len(v)) for f, v in found.items()}
        args.baseline.write_text(json.dumps(dict(sorted(new.items())), indent=1) + "\n")
        return 0
    failed = False
    for file, hits in found.items():
        if len(hits) > base.get(file, 0):
            failed = True
            report(file, hits, len(hits), base.get(file, 0))
    return 1 if failed else 0
