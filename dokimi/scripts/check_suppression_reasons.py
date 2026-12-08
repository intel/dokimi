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

import io
import re
import sys
import tokenize
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ratchet_common import ratchet_main  # noqa: E402 - scripts/ is not a package; the shared ratchet is imported by path

_CODES = r"[A-Z][A-Z0-9]*(?:\s*,\s*[A-Z][A-Z0-9]*)*"
# one directive: line or file-level (``ruff:`` / ``flake8:``) noqa with its codes, type: ignore with its
# codes, or nosec with its optional bandit test ids, so a code is never read as the reason
DIRECTIVE = (r"(?:(?:ruff|flake8)\s*:\s*)?noqa\b(?:\s*:\s*" + _CODES + r")?"
             r"|type:\s*ignore(?:\[[\w, -]+\])?"
             r"|nosec\b(?:\s*:?\s*" + _CODES + r")?")
SUPPRESSION = re.compile(r"#\s*(?:" + DIRECTIVE + r")(.*)$")
OTHER_DIRECTIVE = re.compile(r"#\s*(?:" + DIRECTIVE + r")")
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
        # a following second suppression (another noqa or type-ignore on the same line) is not a reason;
        # it is removed while its ``#`` still marks it, before the separators are stripped
        rest = OTHER_DIRECTIVE.sub("", m.group(1)).strip(" #-\u2014:;")
        if not REASON.search(rest):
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
    return ratchet_main("suppression_reasons_baseline.json", scan, report, argv)


def report(file: str, hits, count: int, baseline: int) -> None:
    for n in hits:
        print(f"::error file=dokimi/{file},line={n}::suppression with no reason ({count} in this file, "
              f"baseline {baseline}). Fix the cause, or write the reason after the code: "
              f"`# noqa: E731 - <why the rule does not apply here>`.")


if __name__ == "__main__":
    sys.exit(main())
