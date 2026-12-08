# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The command line and baseline file the per-file ratchets in ``scripts/`` share.

A ratchet keeps a JSON baseline of per-file counts that may only shrink: ``--update`` lowers or drops
entries and never raises or adds one, and the check fails when a file's count is above its baseline.
``--init`` writes the current counts; it is for a ratchet that has no baseline file yet.

The baseline in the checkout is the candidate's own copy, so the check also compares it with the baseline
at the commit the branch forked from (``base_ref()``): an entry added or raised there fails, and a new site
needs its in-line waiver instead. The comparison is skipped when git, the ref or the file there is missing.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path


def base_ref() -> str:
    """The branch a PR merges into: ``DOKIMI_RATCHET_BASE``, else ``origin/`` plus GitHub's
    ``GITHUB_BASE_REF`` (set on pull_request runs), else ``origin/main``."""
    if os.environ.get("DOKIMI_RATCHET_BASE"):
        return os.environ["DOKIMI_RATCHET_BASE"]
    return "origin/" + (os.environ.get("GITHUB_BASE_REF") or "main")


def base_text(path: Path, ref: str | None = None) -> str | None:
    """``path`` as it was at the commit HEAD forked from ``ref``, or None when that cannot be read."""
    ref = ref or base_ref()
    cwd = path.resolve().parent
    try:
        fork = subprocess.run(["git", "merge-base", "HEAD", ref], cwd=cwd, capture_output=True, text=True,
                              check=False)
        point = fork.stdout.strip() if fork.returncode == 0 else ref
        shown = subprocess.run(["git", "show", f"{point}:./{path.name}"], cwd=cwd, capture_output=True,
                               text=True, check=False)
    except OSError:
        return None
    return shown.stdout if shown.returncode == 0 else None


def grown_past_base(current: Mapping[str, int], base: Mapping[str, int]) -> list[str]:
    """Entries of ``current`` that are absent from ``base`` or above it."""
    out = []
    for f, n in sorted(current.items()):
        if f not in base:
            out.append(f"{f}: added to the baseline at {n}")
        elif n > base[f]:
            out.append(f"{f}: raised in the baseline from {base[f]} to {n}")
    return out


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
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--update", action="store_true", help="lower or drop entries; never raises or adds one")
    mode.add_argument("--init", action="store_true", help="write the current counts (no baseline file yet)")
    args = ap.parse_args(argv)
    found = scan(args.root)
    if args.init:
        if args.baseline.exists():
            ap.error(f"{args.baseline} exists; --init is only for a ratchet with no baseline yet, use --update")
        new = {f: len(v) for f, v in found.items()}
    elif args.update:
        if not args.baseline.exists():
            ap.error(f"{args.baseline} does not exist; write the first one with --init")
        base = json.loads(args.baseline.read_text())
        new = {f: min(len(v), base[f]) for f, v in found.items() if f in base}
    if args.init or args.update:
        args.baseline.write_text(json.dumps(dict(sorted(new.items())), indent=1) + "\n")
        return 0
    base = json.loads(args.baseline.read_text()) if args.baseline.exists() else {}
    failed = False
    for file, hits in found.items():
        if len(hits) > base.get(file, 0):
            failed = True
            report(file, hits, len(hits), base.get(file, 0))
    old = base_text(args.baseline)
    if old is not None:
        for line in grown_past_base(base, json.loads(old)):
            failed = True
            print(f"::error file={args.baseline.name}::{line}. The baseline may only shrink: fix the new site "
                  f"(or use this check's in-line waiver, where it has one) instead of raising its entry.")
    return 1 if failed else 0
