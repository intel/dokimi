# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Every UTF-8 encode and text write in ``dokimi/`` names its error handler (#1619).

Text read from a file name, a JSON or YAML file or a command's output can hold a lone surrogate
(Python decodes a name that is not UTF-8 with ``surrogateescape``, and ``json.load`` accepts
``"\\ud800"``). A strict UTF-8 encode of it raises ``UnicodeEncodeError``, and a command ends in a
traceback and exit 5. This walks every ``*.py`` under the package and flags:

* ``.encode()`` and ``.encode(<utf-8>)`` with no ``errors`` (a second positional argument or
  ``errors=``), where ``<utf-8>`` is a string literal Python reads as UTF-8 (``"utf-8"``,
  ``"utf8"``, ``"UTF-8"``, ``'utf_8'``), positional or ``encoding=``;
* ``.write_text(...)`` with ``encoding=<utf-8>`` and no ``errors``, or ``errors=None``, which selects strict;
* ``open(...)``, ``io.open(...)`` and ``<path>.open(...)`` with a mode that writes (``w``, ``a``, ``x``
  or ``+``, positional or ``mode=``), ``encoding=<utf-8>`` and no ``errors``, or ``errors=None``.

Name the handler by use:

* ``errors="surrogatepass"`` where the bytes go into a hash or digest, or are compared as bytes:
  valid text gives the same bytes, so no stored digest, key or directory name moves.
* ``errors="replace"`` where the text is written to a file or sent: a lone surrogate becomes ``?``.
* ``errors="strict"`` where the raise is the guard, because a caller catches the
  ``UnicodeEncodeError`` and turns it into a refusal, a row or a note.

A literal ``*(...)``, ``*[...]`` or ``**{"key": ...}`` is read as the arguments it holds. Not covered: a ``*`` or
``**`` of anything else (``**options``), an encode through a helper, ``bytes(text, "utf-8")``, an encoding that is not a string
literal, other codecs, and the decoding side. There is no baseline file and no waiver::

    python scripts/check_encoding_errors.py [PATH ...]   # default: the dokimi package; exit 1 on a finding
"""

from __future__ import annotations

import argparse
import ast
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "dokimi"

_UTF8_NAMES = frozenset({"utf8", "utf", "u8", "utf8ucs2", "utf8ucs4", "cp65001"})
_WRITE_MODE_CHARS = frozenset("wax+")
_ADVICE = (
    'Name the handler: errors="surrogatepass" where the bytes go into a hash or digest, '
    'errors="replace" where the text is written or sent, errors="strict" where a caller catches '
    "the UnicodeEncodeError (the raise is the guard)."
)


def _is_utf8(node: ast.expr | None) -> bool:
    if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
        return False
    name = node.value.strip().lower().replace("-", "").replace("_", "").replace(" ", "")
    return name in _UTF8_NAMES


def _is_write_mode(node: ast.expr | None) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and bool(_WRITE_MODE_CHARS & set(node.value))
    )


def _arg(call: ast.Call, index: int, name: str) -> ast.expr | None:
    """The argument at positional ``index`` or keyword ``name``; None when absent."""
    if index < len(call.args):
        return call.args[index]
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _no_handler(call: ast.Call, index: int) -> bool:
    """True when ``errors`` is omitted or a literal ``None``, which both select strict encoding."""
    node = _arg(call, index, "errors")
    return node is None or (isinstance(node, ast.Constant) and node.value is None)


def _unpacked(call: ast.Call) -> ast.Call | None:
    """The call with each literal ``*(a, b)`` and ``**{"k": v}`` written out; None when a pack is not a literal."""
    args: list[ast.expr] = []
    for arg in call.args:
        if not isinstance(arg, ast.Starred):
            args.append(arg)
        elif isinstance(arg.value, (ast.Tuple, ast.List)) and not any(isinstance(e, ast.Starred) for e in arg.value.elts):
            args.extend(arg.value.elts)
        else:
            return None
    keywords: list[ast.keyword] = []
    for kw in call.keywords:
        if kw.arg is not None:
            keywords.append(kw)
        elif isinstance(kw.value, ast.Dict) and all(
            isinstance(k, ast.Constant) and isinstance(k.value, str) for k in kw.value.keys
        ):
            keywords.extend(
                ast.keyword(arg=k.value, value=v) for k, v in zip(kw.value.keys, kw.value.values, strict=True)  # type: ignore[union-attr]
            )
        else:
            return None
    return ast.Call(func=call.func, args=args, keywords=keywords)


def _flagged(call: ast.Call) -> bool:
    func = call.func
    unpacked = _unpacked(call)
    if unpacked is None:
        return False
    call = unpacked
    if isinstance(func, ast.Attribute):
        if func.attr == "encode":
            if _arg(call, 1, "errors") is not None:
                return False
            encoding = _arg(call, 0, "encoding")
            return encoding is None or _is_utf8(encoding)
        if func.attr == "write_text":
            return _is_utf8(_arg(call, 1, "encoding")) and _no_handler(call, 2)
        if func.attr == "open":
            builtin_layout = isinstance(func.value, ast.Name) and func.value.id == "io"
            return _open_flagged(call, builtin_layout)
        return False
    if isinstance(func, ast.Name) and func.id == "open":
        return _open_flagged(call, True)
    return False


def _open_flagged(call: ast.Call, builtin_layout: bool) -> bool:
    """``open(file, mode, buffering, encoding, errors)`` or ``Path.open(mode, buffering, encoding, errors)``."""
    shift = 0 if builtin_layout else 1
    return (
        _is_write_mode(_arg(call, 1 - shift, "mode"))
        and _is_utf8(_arg(call, 3 - shift, "encoding"))
        and _no_handler(call, 4 - shift)
    )


def findings(path: Path) -> Iterator[tuple[int, str]]:
    """``(line, call text)`` for each flagged call in one file."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _flagged(node):
            text = ast.unparse(node).splitlines()[0]
            yield node.lineno, text if len(text) <= 100 else text[:97] + "..."


def _files(paths: Sequence[Path]) -> Iterator[Path]:
    for path in paths:
        yield from sorted(path.rglob("*.py")) if path.is_dir() else [path]


def _shown(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0] if __doc__ else None)
    parser.add_argument("paths", nargs="*", type=Path, help="files or directories (default: the package)")
    args = parser.parse_args(argv)
    found = 0
    for path in _files(args.paths or [PACKAGE]):
        for line, text in sorted(findings(path)):
            print(f"{_shown(path)}:{line}: {text}")
            found += 1
    if found:
        print(f"{found} encode or write without errors=. {_ADVICE} See #1619.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
