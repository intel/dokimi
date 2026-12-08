# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""PROPOSED (not in the repo): every lint or type suppression says why, after a `` - ``.

tests/test_noqa_reasons.py covers only BLE001/S110/S112. Every other ``# noqa: X`` and ``# type: ignore[x]``
may be added bare: at 13715e4c this script finds 175 reasonless suppressions in 92 files, and all suppressions
(src+tests) went from 34 (2026-10-15) to 372 (2026-12-06) while the package grew 3x.

Ratchet: a file's count of reasonless suppressions may only shrink. A new one fails with the form to use:
``# type: ignore[attr-defined]  - <what the type checker cannot see and why>``.

    python scripts/check_suppression_reasons.py [--root dokimi/] [--baseline scripts/suppression_reasons_baseline.json] [--update]
"""
from __future__ import annotations

import argparse
import io
import json
import re
import sys
import tokenize
from pathlib import Path

SUPPRESSION = re.compile(r"#\s*(?:noqa\b(?::\s*[A-Z][A-Z0-9]*(?:\s*,\s*[A-Z][A-Z0-9]*)*)?|type:\s*ignore(?:\[[\w, -]+\])?|nosec\b)(.*)$")
REASON = re.compile(r"\S{3,}")
SKIP = ("benchmarks/", "data/", "tests/fixtures/")


def bare(path: Path) -> list[int]:
    out = []
    text = path.read_text(encoding="utf-8")
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type != tokenize.COMMENT:
            continue
        m = SUPPRESSION.match(tok.string)
        if not m:
            continue
        rest = m.group(1).strip(" #-\u2014:;")
        # a following second suppression ("# noqa: F401  # type: ignore") is not a reason
        if not REASON.search(re.sub(SUPPRESSION.pattern, "", rest)):
            out.append(tok.start[0])
    return out


def scan(root: Path) -> dict[str, list[int]]:
    found = {}
    for sub in ("dokimi", "tests", "scripts"):
        for p in sorted((root / sub).rglob("*.py")):
            rel = p.relative_to(root).as_posix()
            if rel.startswith(SKIP):
                continue
            lines = bare(p)
            if lines:
                found[rel] = lines
    return found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--baseline", type=Path, default=Path(__file__).with_name("suppression_reasons_baseline.json"))
    ap.add_argument("--update", action="store_true")
    args = ap.parse_args(argv)
    found = scan(args.root)
    base: dict[str, int] = json.loads(args.baseline.read_text()) if args.baseline.exists() else {}
    if args.update:
        new = {f: (min(len(v), base[f]) if f in base else len(v)) for f, v in found.items()}
        args.baseline.write_text(json.dumps(dict(sorted(new.items())), indent=1) + "\n")
        return 0
    failed = False
    for file, lines in found.items():
        if len(lines) > base.get(file, 0):
            failed = True
            for n in lines:
                print(f"::error file=dokimi/{file},line={n}::suppression with no reason ({len(lines)} in this file, "
                      f"baseline {base.get(file, 0)}). Fix the cause, or write the reason after the code: "
                      f"`# noqa: E731 - <why the rule does not apply here>`.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
