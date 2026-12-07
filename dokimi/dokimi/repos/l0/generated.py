# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The outputs a build file declares with a literal name, to settle a missing path from the build rule (#1708).

Read: Meson ``custom_target(output: ...)`` and ``configure_file(output: ...)`` (a string or a list of strings), CMake
``add_custom_command(OUTPUT ...)`` and ``configure_file(<input> <output>)``, and the ``out`` and ``outs`` names of a Bazel
BUILD file (``adapters._build_names``; a target ``name`` is no output). A leading ``${CMAKE_CURRENT_SOURCE_DIR}``,
``${CMAKE_CURRENT_BINARY_DIR}``, ``${CMAKE_SOURCE_DIR}`` or ``${CMAKE_BINARY_DIR}`` of a CMake output is resolved. Any
other computed name (a variable, ``@BASENAME@``, ``${...}``, any string with ``@`` or ``$``) is skipped, and so is a build
file that holds none.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .gitignore import IGNORES_IT

GENERATES_IT = " generates it in the build directory"  # ends the reason of a path a build rule declares as an output
_MESON_TOKEN = re.compile(r"'''[\s\S]*?'''|'(?:\\.|[^'\\\n])*'|#[^\n]*|[A-Za-z_]\w*|\S")
_CMAKE_TOKEN = re.compile(r'#\[(=*)\[[\s\S]*?\]\1\]|#[^\n]*|"(?:\\.|[^"\\])*"|[()]|[^\s()"#]+')
_CMAKE_DIR = re.compile(r"\$\{CMAKE_(CURRENT_)?(?:SOURCE|BINARY)_DIR\}/")
_CMAKE_KEYWORDS =frozenset({
    "COMMAND", "ARGS", "DEPENDS", "BYPRODUCTS", "MAIN_DEPENDENCY", "IMPLICIT_DEPENDS", "WORKING_DIRECTORY", "COMMENT",
    "DEPFILE", "JOB_POOL", "JOB_SERVER_AWARE", "VERBATIM", "APPEND", "USES_TERMINAL", "COMMAND_EXPAND_LISTS",
    "DEPENDS_EXPLICIT_ONLY", "CODEGEN", "TARGET", "PRE_BUILD", "PRE_LINK", "POST_BUILD"})
BUILD_FILES = ("meson.build", "CMakeLists.txt", "BUILD", "BUILD.bazel")
Token = tuple[str, int]  # text, line
BuildNames = Callable[..., tuple[set[str], bool]]  # adapters._build_names(text, outputs_only=...)


@dataclass(frozen=True)
class Output:
    name: str  # the last segment of what the build file declares
    path: str  # relative to the build directory: the build file's directory and the declared name
    file: str
    line: int
    kind: str  # the rule: custom_target, configure_file, add_custom_command, or the Bazel outs
    target: str = ""

    def rule(self) -> str:
        """``meson.build:146 (`custom_target` `gen_c`)``."""
        return f"{self.file}:{self.line} (`{self.kind}`" + (f" `{self.target}`)" if self.target else ")")


def _output(file: str, name: str, line: int, kind: str, target: str = "") -> Output | None:
    """The output ``name`` of ``file``'s build rule; ``None`` for a computed name or one outside the build directory."""
    path = posixpath.normpath(posixpath.join(posixpath.dirname(file), name))
    if not name or name != name.strip() or name.startswith("/") or any(c in name for c in "@$\\<>%;") \
            or path.startswith("..") or path == ".":
        return None
    return Output(posixpath.basename(name), path, file, line, kind, target)


def _tokens(rx: re.Pattern[str], text: str) -> list[Token]:
    out: list[Token] = []
    line = last = 0
    for m in rx.finditer(text):
        line += text.count("\n", last, m.start())
        last = m.start()
        if not m.group().startswith("#"):  # a comment is no token
            out.append((m.group(), line + 1))
    return out


def _delta(tok: str) -> int:
    return 1 if tok in ("(", "[", "{") else -1 if tok in (")", "]", "}") else 0


def _span(toks: list[Token], at: int) -> list[Token]:
    """The tokens between the ``(`` at ``toks[at]`` and its ``)``; the rest of the file when it never closes."""
    depth, body = 0, []
    for tok in toks[at:]:
        depth += _delta(tok[0])
        if depth == 0:
            break
        body.append(tok)
    return body[1:]


def _str(tok: Token) -> str | None:
    """The text of a single-quoted Meson string, ``None`` for any other token."""
    return tok[0][1:-1] if tok[0][:1] == "'" and not tok[0].startswith("'''") else None


def _strings(rest: list[Token]) -> list[Token]:
    """The strings that stand alone in the value ``rest`` starts with: one string, or those of a list (not ``'a' + x``)."""
    if not rest:
        return []
    if rest[0][0] != "[":
        return [rest[0]] if _str(rest[0]) is not None and (len(rest) == 1 or rest[1][0] == ",") else []
    depth, out = 0, []
    for j, tok in enumerate(rest):
        if depth == 1 and _str(tok) is not None and rest[j - 1][0] in ("[", ",") and j + 1 < len(rest) \
                and rest[j + 1][0] in (",", "]"):
            out.append(tok)
        depth += _delta(tok[0])
        if depth == 0:
            break
    return out


def _meson_values(args: list[Token]) -> list[Token]:
    """The literal strings of the top-level ``output:`` argument of a call."""
    depth = 0
    for i, (tok, _) in enumerate(args):
        if depth == 0 and tok == "output" and i + 1 < len(args) and args[i + 1][0] == ":":
            return _strings(args[i + 2:])
        depth += _delta(tok)
    return []


def _meson(file: str, text: str) -> list[Output]:
    toks = _tokens(_MESON_TOKEN, text)
    found: list[Output | None] = []
    for i, (tok, _) in enumerate(toks):
        if tok not in ("custom_target", "configure_file") or i + 1 >= len(toks) or toks[i + 1][0] != "(" \
                or (i and toks[i - 1][0] == "."):
            continue
        args = _span(toks, i + 1)
        target = _str(args[0]) if tok == "custom_target" and len(args) > 1 and args[1][0] == "," else None
        found += [_output(file, str(_str(v)), v[1], tok, target or "") for v in _meson_values(args)]
    return [o for o in found if o]


def _cmake_commands(text: str) -> list[tuple[str, list[Token]]]:
    """``(name, arguments)`` of each command call, the name in lower case; an argument in a nested ``(`` is left out."""
    toks = _tokens(_CMAKE_TOKEN, text)
    calls: list[tuple[str, list[Token]]] = []
    for i, (tok, _) in enumerate(toks[:-1]):
        if toks[i + 1][0] != "(" or tok in ("(", ")") or tok[:1] == '"':
            continue
        depth, args = 0, []
        for arg, line in toks[i + 1:]:
            if arg in ("(", ")"):
                depth += 1 if arg == "(" else -1
                if depth == 0:
                    break
            elif depth == 1:
                args.append((arg[1:-1] if arg[:1] == '"' else arg, line))
        calls.append((tok.lower(), args))
    return calls


def _cmake_path(file: str, arg: str) -> str:
    """``arg`` with a leading ``${CMAKE_*_DIR}`` made relative to the directory of ``file``; any other ``${...}`` stays.

    ``CMAKE_CURRENT_SOURCE_DIR`` and ``CMAKE_CURRENT_BINARY_DIR`` are the directory of ``file``, ``CMAKE_SOURCE_DIR`` and
    ``CMAKE_BINARY_DIR`` the repository root.
    """
    m = _CMAKE_DIR.match(arg)
    if not m:
        return arg
    rest = arg[m.end():]
    return rest if m.group(1) else posixpath.relpath(posixpath.normpath(rest), posixpath.dirname(file) or ".") if rest else ""


def _cmake(file: str, text: str) -> list[Output]:
    found: list[Output | None] = []
    for name, args in _cmake_commands(text):
        words = [a for a, _ in args]
        if name == "add_custom_command" and "OUTPUT" in words:
            rest = args[words.index("OUTPUT") + 1:]
            for arg, line in rest[:next((j for j, (a, _) in enumerate(rest) if a in _CMAKE_KEYWORDS), len(rest))]:
                found.append(_output(file, _cmake_path(file, arg), line, name))
        elif name == "configure_file" and len(args) >= 2:
            found.append(_output(file, _cmake_path(file, args[1][0]), args[1][1], name))
    return [o for o in found if o]


def _bazel(scan: Any, file: str, build_names: BuildNames) -> list[Output]:
    names, _ = scan.cached(f"bazel_outs:{file}", lambda: build_names(scan.text(file), outputs_only=True))
    rows = scan.text(file).splitlines()
    found = [_output(file, n, next((i for i, row in enumerate(rows, 1) if f'"{n}"' in row or f"'{n}'" in row), 1),
                     "outs") for n in sorted(names)]
    return [o for o in found if o]


def outputs(scan: Any, build_names: BuildNames) -> tuple[dict[str, Output], dict[str, Output]]:
    """The declared outputs of the snapshot ``scan`` holds, by name and by path relative to the build directory.

    The first declaration in path order wins a name or a path that two build files declare. ``build_names`` is the
    Bazel reader of ``adapters``, which imports core and so cannot be imported here.
    """
    def read() -> tuple[dict[str, Output], dict[str, Output]]:
        build = [f for f in sorted(scan.files) if posixpath.basename(f) in BUILD_FILES or f.endswith(".cmake")]
        scan.preload(build)
        by_name: dict[str, Output] = {}
        by_path: dict[str, Output] = {}
        for f in build:
            base = posixpath.basename(f)
            found = _meson(f, scan.text(f)) if base == "meson.build" else _bazel(scan, f, build_names) if base.startswith("BUILD") \
                else _cmake(f, scan.text(f))
            for o in found:
                by_name.setdefault(o.name, o)
                by_path.setdefault(o.path, o)
        return by_name, by_path
    return scan.cached("generated_outputs", read)


def rule_for(scan: Any, build_names: BuildNames, paths: list[str], bare: str) -> str:
    """The build rule that declares ``bare`` (a name alone) or one of ``paths`` as an output, or ``""``."""
    by_name, by_path = outputs(scan, build_names)
    if bare and bare in by_name:
        return by_name[bare].rule()
    return next((by_path[p].rule() for p in paths if p in by_path), "")


def settle(scan: Any, build_names: BuildNames, paths: list[str], bare: str, why: str,
           status: str, ignore_text: str) -> tuple[str, str]:
    """Status and reason of a path the tree lacks: ``unresolved`` with the ``.gitignore`` rule (``ignore_text``) and the build rule.

    A ``fail`` is lifted by a ``.gitignore`` rule, or by a build rule that declares the path itself (equal to the output's
    path relative to the build directory); any other path under a directory the tree holds is a rename, whatever the
    build writes there.
    """
    built = rule_for(scan, build_names, paths, bare)
    if not ignore_text and not built:
        return status, why
    reason = why
    if ignore_text:
        reason += f"; {ignore_text}{IGNORES_IT}"
        scan.cached("gitignored", dict)[reason] = ignore_text
    if built:
        reason += f"; {built}{GENERATES_IT}"
        scan.cached("generated", dict)[reason] = built
    return "unresolved", reason
