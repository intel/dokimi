# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""A count read from a parsed harness or CLI result is not converted with a bare ``int(...)``.

``json.loads`` accepts ``NaN``, ``Infinity`` and ``-Infinity``, so ``int(value)`` of a number read from a result raises
``ValueError`` or ``OverflowError`` out of the reader, takes ``True`` for 1 and returns a negative as a count
(#1978, #1980, #2006). The harness readers share one rule: a finite number of 0 or more (a fraction is truncated), else the
count is not reported (``harnesses/claude_json._count``, which ``harnesses/benchflow`` also uses). ``llm_cli._count`` is
its own rule: it returns 0, not "not reported", for a fraction, NaN or a negative.

Flags, in ``dokimi/harnesses/`` and ``dokimi/llm_cli.py``, each call of ``int(x)`` with one argument that is not a literal,
a ``len(...)`` or a regular-expression group. Ratchet: a file's count may only shrink. A value that is not read from a
parsed document (a computed duration, an argument already checked) says so with ``# count-ok: <reason>`` on the call's line.

    python scripts/check_count_reads.py [--root dokimi/] [--baseline scripts/count_reads_baseline.json] [--update]
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ratchet_common import py_files, ratchet_main, waived_lines  # noqa: E402 - scripts/ is not a package; the shared ratchet is imported by path

WAIVER = re.compile(r"#\s*count-ok:\s*\S")
# the readers of a harness or CLI result; a path relative to the root of the scan
READERS = ("dokimi/harnesses/", "dokimi/llm_cli.py")


def _is_safe_argument(arg: ast.expr) -> bool:
    """A literal, ``len(...)`` or ``<match>.group(...)``: never a number read from a document."""
    if isinstance(arg, ast.Constant):
        return True
    if isinstance(arg, ast.Call):
        func = arg.func
        return (isinstance(func, ast.Name) and func.id == "len") or (isinstance(func, ast.Attribute) and func.attr == "group")
    return False


def sites(path: Path) -> list[int]:
    """The line of each ``int(x)`` call in ``path`` that takes one argument which could be a parsed number: a line
    with two calls is listed twice, so a call added to a baselined line is a new site."""
    text = path.read_text(encoding="utf-8")
    waived = waived_lines(text, WAIVER)
    return sorted(n.lineno for n in ast.walk(ast.parse(text))
                  if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "int"
                  and len(n.args) == 1 and not n.keywords and not _is_safe_argument(n.args[0])
                  and n.lineno not in waived)


def scan(root: Path) -> dict[str, list[int]]:
    out = {}
    for p in py_files(root / "dokimi"):
        rel = p.relative_to(root).as_posix()
        if rel.startswith(READERS):
            s = sites(p)
            if s:
                out[rel] = s
    return out


def describe(file: str, hit: object) -> tuple[int, str, str]:
    return (hit if isinstance(hit, int) else 0, "This converts a value read from a parsed result with int(), which raises on NaN and an infinity and "
            "takes True and a negative as a count",
            "read the count with the rule of harnesses/claude_json._count (a finite number of 0 or more, else None), "
            "or end the line with `# count-ok: <reason>` when the value is not read from a document")


def main(argv: list[str] | None = None) -> int:
    return ratchet_main("count_reads_baseline.json", scan, describe, argv)


if __name__ == "__main__":
    sys.exit(main())
