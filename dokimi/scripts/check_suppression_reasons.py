# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Every lint or type suppression says why, after a `` - ``.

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

# codes separated by commas and/or spaces, as ruff reads them (``F401, F811`` or ``F401 F811``)
_CODES = r"[A-Z][A-Z0-9]*(?:(?:\s*,\s*|\s+)[A-Z][A-Z0-9]*)*"
# one directive: line or file-level (``ruff:`` / ``flake8:``) noqa with its codes, type: ignore with its
# codes, or nosec with its optional bandit test ids, so a code is never read as the reason
DIRECTIVE = (r"(?:(?:ruff|flake8)\s*:\s*)?(?i:noqa)\b(?:\s*:\s*" + _CODES + r")?"
             r"|type:\s*ignore(?:\[[\w, -]+\])?"
             r"|nosec\b(?:\s*:?\s*" + _CODES + r")?")
SUPPRESSION = re.compile(r"#\s*(?:" + DIRECTIVE + r")(.*)$")
# directives that may share the comment and are not a reason: another suppression, a coverage pragma, a
# formatter's or import sorter's switch
OTHER_DIRECTIVE = re.compile(r"#\s*(?:" + DIRECTIVE + r"|pragma:\s*no\s*(?:cover|branch)\b|fmt:\s*(?:skip|off|on)\b"
                             r"|isort:\s*(?:skip|off|on)\w*)")
REASON = re.compile(r"\S{3,}")
SKIP = ("benchmarks/", "data/", "tests/fixtures/")


def bare(path: Path) -> list[int]:
    out = []
    text = path.read_text(encoding="utf-8")
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type != tokenize.COMMENT:
            continue
        # ruff honours a suppression anywhere in the comment, also after a formatter switch, not only first
        m = SUPPRESSION.search(tok.string)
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
    return ratchet_main("suppression_reasons_baseline.json", scan, describe, argv)


def describe(file: str, hit: int) -> tuple[int, str, str]:
    return (hit, "This turns off a code warning without saying why",
            "write the reason after it, like `# noqa: E731 - <why the rule does not apply here>`")


if __name__ == "__main__":
    sys.exit(main())
