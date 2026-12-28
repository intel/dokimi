# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The outputs a build file declares with a literal name, to settle a missing path from the build rule (#1708).

Read: Meson ``custom_target(output: ...)`` and ``configure_file(output: ...)`` (a string or a list of strings), CMake
``add_custom_command(OUTPUT ...)`` and ``configure_file(<input> <output>)``, the executable of CMake ``add_executable(<name> ...)``
(not an ``IMPORTED`` or ``ALIAS`` target) and of Meson ``executable('<name>', ...)``, as ``<name>`` and ``<name>.exe`` (a library
is left out: its file name depends on the platform; #2113), the output of a Meson ``generator(prog, output: '@BASENAME@')``
for each literal argument of its ``.process('src/x.c.src')`` (``@BASENAME@`` and ``@PLAINNAME@`` are expanded; a variable or a
list built elsewhere is skipped; a call belongs to the generator assigned last before it; ``preserve_path_from:
meson.current_source_dir()`` keeps the source's directory and any other root skips the call; #1734), and the ``out`` and ``outs`` names of a Bazel
BUILD file (``adapters._build_names``; a target ``name`` is no output, nor is an ``out`` in a ``dict(...)``), the ``<file name>.c`` (``_impl.pyx.c``; ``.cpp`` with
``override_options: ['cython_language=cpp']``) Meson's Cython step writes for each literal ``.pyx`` source of a Meson ``extension_module`` (#1735), and the files the root
``pyproject.toml`` declares as generated (#2105): each ``path`` of ``[[tool.scikit-build.generate]]``, ``version_file`` and
``write_to`` of ``[tool.setuptools_scm]``, ``version-file`` of ``[tool.hatch.build.hooks.vcs]``, relative to the repository
root, whatever ``build-backend`` names. A table or value of the wrong shape adds nothing. A leading
``${CMAKE_CURRENT_SOURCE_DIR}``, ``${CMAKE_CURRENT_BINARY_DIR}``, ``${CMAKE_SOURCE_DIR}`` or ``${CMAKE_BINARY_DIR}`` of a
CMake output is resolved (the last two to the highest directory above the file that holds a ``CMakeLists.txt``); a ``configure_file`` output that ends in ``/`` is a directory, and the file is the input's name
in it. Any other computed name (a variable, ``@BASENAME@``, ``${...}``, any string with ``@`` or ``$``) is skipped, and so
is a build file that holds none, and a name with a drive (``C:/x``).

Besides the declared outputs, a missing path whose ``<path>.in`` the tree tracks is settled by that template, as a rule
of kind ``template`` that names the ``.in`` file (#1733); a declared output wins. Another path under a directory a build writes into is
still a rename (:func:`settle`).
"""

from __future__ import annotations

import dataclasses
import posixpath
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .gitignore import IGNORES_IT

GENERATES_IT = " generates it when the project is built"  # ends the reason of a path a build rule declares as an output (the build directory, or the source tree for a version file)
_MESON_TOKEN = re.compile(r"'''[\s\S]*?'''|'(?:\\.|[^'\\\n])*'|#[^\n]*|\\\r?\n|[A-Za-z_]\w*|\S")
_MESON_CALLS = frozenset({"custom_target", "configure_file", "executable", "generator", "extension_module"})
_IDENT = re.compile(r"[A-Za-z_]\w*")
_MESON_ESCAPE = re.compile(r"\\(?:U[0-9A-Fa-f]{8}|u[0-9A-Fa-f]{4}|x[0-9A-Fa-f]{2}|[0-7]{1,3}|N\{[^}\\]+\}|[\\'abfnrtv])")  # the escapes of a single-quoted Meson string
_GENERATED_NAME = re.compile(r"@(BASENAME|PLAINNAME)@")
_CMAKE_TOKEN = re.compile(r'#\[(=*)\[[\s\S]*?\]\1\]|#[^\n]*|\[(=*)\[[\s\S]*?\]\2\]|"(?:\\[\s\S]|[^"\\])*"|[()]|(?:\\[\s\S]|[^\s()"#\\])+')  # an unquoted argument: `\(`, `\)`, `\"` and `\#` are escaped characters, not syntax
_CMAKE_BRACKET = re.compile(r"\[(=*)\[\n?([\s\S]*?)\]\1\]")  # a bracket argument: its first newline is not part of it
_CMAKE_CONTINUATION = re.compile(r"\\\r?\n")  # a line continuation of a quoted argument
_CMAKE_DIR = re.compile(r"\$\{CMAKE_(CURRENT_)?(?:SOURCE|BINARY)_DIR\}/")
_CMAKE_LIST_SEPARATOR = re.compile(r"(?<!\\);")  # the `;` that splits an unquoted argument into a list
_DRIVE = re.compile(r"[A-Za-z]:")  # `C:/x`: an absolute Windows path, outside the build directory
_CMAKE_KEYWORDS = frozenset({
    "COMMAND", "ARGS", "DEPENDS", "BYPRODUCTS", "MAIN_DEPENDENCY", "IMPLICIT_DEPENDS", "WORKING_DIRECTORY", "COMMENT",
    "DEPFILE", "JOB_POOL", "JOB_SERVER_AWARE", "VERBATIM", "APPEND", "USES_TERMINAL", "COMMAND_EXPAND_LISTS",
    "DEPENDS_EXPLICIT_ONLY", "CODEGEN", "TARGET", "PRE_BUILD", "PRE_LINK", "POST_BUILD"})
BUILD_FILES = ("meson.build", "CMakeLists.txt", "BUILD", "BUILD.bazel")
Token = tuple[str, int]  # text, line
BuildNames = Callable[..., tuple[set[str], bool]]  # adapters._build_names(text, outputs_only=...)


@dataclass(frozen=True)
class Output:
    name: str  # the last segment of what the build file declares
    path: str  # relative to the build directory: the build file's directory and the declared name; "" when that is not known
    file: str
    line: int
    kind: str  # the rule: custom_target, configure_file, add_custom_command, or the Bazel outs
    target: str = ""
    label: str = ""  # the whole rule text, for a rule that is no build-file call (``pyproject.toml:6 (`[[tool.scikit-build.generate]]` path)``)

    def rule(self) -> str:
        """``meson.build:146 (`custom_target` `gen_c`)``."""
        if self.label:
            return self.label
        return f"{self.file}:{self.line} (`{self.kind}`" + (f" `{self.target}`)" if self.target else ")")


def _output(file: str, name: str, line: int, kind: str, target: str = "", exact: bool = True) -> Output | None:
    """The output ``name`` of ``file``'s build rule; ``None`` for a computed name or one outside the build directory.

    ``exact`` is false for a name whose directory the build file does not fix (see :func:`_cmake`): only its last segment is kept.
    """
    path = posixpath.normpath(posixpath.join(posixpath.dirname(file), name))
    # mutation-ok[drop-clause]: an empty name is the build file's own directory, which the tree holds, so no missing path equals it
    if not name or name.startswith("/") or _DRIVE.match(name) or any(c in name for c in "@$\\<>%;") \
            or path.startswith("..") or path == ".":
        return None
    return Output(posixpath.basename(name), path if exact else "", file, line, kind, target)


def _tokens(rx: re.Pattern[str], text: str, joined: set[int] | None = None) -> list[Token]:
    """The tokens of ``text`` with their lines; a comment is no token, nor is the ``\\`` that ends a Meson line, whose line goes into ``joined``."""
    out: list[Token] = []
    line = last = 0
    for m in rx.finditer(text):
        line += text.count("\n", last, m.start())
        last = m.start()
        if joined is not None and m.group().startswith("\\"):
            joined.add(line + 1)
        elif not m.group().startswith("#"):
            out.append((m.group(), line + 1))
    return out


def _delta(tok: str) -> int:
    return 1 if tok in ("(", "[", "{") else -1 if tok in (")", "]", "}") else 0


def _span(toks: list[Token], at: int) -> list[Token]:
    """The tokens between the ``(`` at ``toks[at]`` and its ``)``; the rest of the file when it never closes."""
    depth, body = 0, []
    for j in range(at, len(toks)):  # by index: a slice of the rest copies it for every call
        depth += _delta(toks[j][0])
        if depth == 0:
            break
        body.append(toks[j])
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
            return out if j + 1 == len(rest) or rest[j + 1][0] == "," else []  # `[...][1]` is one of the names, not the list
    return out


def _meson_values(args: list[Token]) -> list[Token]:
    """The literal strings of the top-level ``output:`` argument of a call."""
    depth = 0
    for i, (tok, _) in enumerate(args):
        if depth == 0 and tok == "output" and i + 1 < len(args) and args[i + 1][0] == ":":
            return _strings(args[i + 2:])
        depth += _delta(tok)
    return []


def _pieces(args: list[Token]) -> list[list[Token]]:
    """The arguments of a call, split at the commas that are not inside a ``(``, ``[`` or ``{``."""
    out: list[list[Token]] = []
    cur: list[Token] = []
    depth = 0
    for tok in args:
        if depth == 0 and tok[0] == ",":
            out.append(cur)
            cur = []
            continue
        depth += _delta(tok[0])
        cur.append(tok)
    return [*out, cur] if cur else out  # mutation-ok[take-branch]: an empty last piece (a trailing comma) holds no string and no keyword, so every caller reads it as nothing


_CURRENT_DIR = ["meson", ".", "current_source_dir", "(", ")"]


def _statement_end(toks: list[Token], start: int, joined: set[int]) -> int:
    """The index of the first token of the statement after the one whose value starts at ``start``: the first token on a later line outside every bracket, and on no line a ``\\`` continues."""
    depth = 0
    for m in range(start, len(toks)):
        if depth == 0 and m > start and toks[m][1] > toks[m - 1][1] and toks[m][1] - 1 not in joined:
            return m
        depth += _delta(toks[m][0])
    return len(toks)  # mutation-ok[return-none]: the caller reads a key only below ``len(toks) - 3``, so the end-of-file key is never looked up


def _processed(toks: list[Token], joined: set[int]) -> dict[int, list[tuple[Token, bool]]]:
    """The literal strings each ``VAR.process(...)`` call passes, by the token of the ``VAR =`` it follows, with whether the source's directory is kept.

    A string or a list of strings stands alone; a variable, a call, a keyword argument and a list built elsewhere
    (``'a' + x``) are skipped. A call after ``VAR`` is assigned again belongs to the new value. ``preserve_path_from:
    meson.current_source_dir()`` keeps the directory of each source in the output's path; a call with any other
    ``preserve_path_from`` is skipped, since its root is not known here.
    """
    live: dict[str, int] = {}
    due: dict[int, list[tuple[str, int]]] = {}  # an assignment binds its name once its right-hand side has been read
    out: dict[int, list[tuple[Token, bool]]] = {}
    # mutation-ok[bump-int]: a name at the fourth token from the end can only be a `.process(` with no arguments, or an assignment with nothing after it to read
    for j in range(len(toks) - 3):
        live.update(due.pop(j, []))
        name = toks[j][0]
        # mutation-ok[drop-clause]: a name that is no identifier before an `=` (`+=`) is never followed by `.process(`, so what it binds is never read
        if toks[j + 1][0] == "=" and toks[j + 2][0] != "=" and _IDENT.fullmatch(name):
            due.setdefault(_statement_end(toks, j + 2, joined), []).append((name, j))
        elif name in live and toks[j + 1][0] == "." and toks[j + 2][0] == "process" and toks[j + 3][0] == "(" \
                and not (j and toks[j - 1][0] == "."):
            pieces = _pieces(_span(toks, j + 3))
            keep = [texts[1:] for texts in ([t[0] for t in p] for p in pieces) if texts[:1] == ["preserve_path_from"]]
            if all(root == [":", *_CURRENT_DIR] for root in keep):
                out.setdefault(live[name], []).extend((t, bool(keep)) for p in pieces for t in _strings(p))
    return out


def _expand(template: str, source: str) -> str:
    """``template`` with ``@BASENAME@`` and ``@PLAINNAME@`` replaced by the file name of ``source`` without its last suffix, and by it."""
    base = posixpath.basename(source)
    names = {"BASENAME": posixpath.splitext(base)[0], "PLAINNAME": base}
    return _GENERATED_NAME.sub(lambda m: names[m.group(1)], template)


def _meson_generator(file: str, var: str, args: list[Token], sources: list[tuple[Token, bool]]) -> list[Output | None]:
    """``var = generator(prog, output: '@BASENAME@', ...)`` writes, for each literal ``var.process('src/x.c.src')``, ``x.c`` (#1734).

    ``@BASENAME@`` is the input's file name without its last suffix and ``@PLAINNAME@`` the file name; any other ``@``
    or ``$`` leaves the name to ``_output``, which skips it. ``sources`` are the ``.process()`` arguments of this assignment,
    each with whether the call keeps the source's directory (``src/x.c.src`` writes ``src/x.c``, with ``output: '@BASENAME@'``).
    """
    out: list[Output | None] = []
    for template in _meson_values(args):
        for source, keep in sources:
            path = str(_str(source))
            name = _expand(str(_str(template)), path)
            out.append(_output(file, posixpath.join(posixpath.dirname(path), name) if keep else name, template[1], "generator", var))
    return out


def _meson(file: str, text: str) -> list[Output]:
    joined: set[int] = set()
    toks = _tokens(_MESON_TOKEN, text, joined)
    processed = _processed(toks, joined)
    found: list[Output | None] = []
    for i, (tok, _) in enumerate(toks):
        if tok not in _MESON_CALLS or i + 1 >= len(toks) or toks[i + 1][0] != "(" or (i and toks[i - 1][0] == "." and tok != "extension_module"):
            continue  # `py.extension_module(...)` is a method of the Python module, the one call read after a `.`
        args = _span(toks, i + 1)
        if tok == "extension_module":
            found += _meson_extension(file, args)
        elif tok == "executable":
            found += _meson_executable(file, args)
        elif tok == "generator":
            var = toks[i - 2][0] if i >= 2 and toks[i - 1][0] == "=" and _IDENT.fullmatch(toks[i - 2][0]) else ""
            found += _meson_generator(file, var, args, processed.get(i - 2, []))
        else:
            target = _str(args[0]) if tok == "custom_target" and len(args) > 1 and args[1][0] == "," else None
            found += [_output(file, str(_str(v)), v[1], tok, target or "") for v in _meson_values(args)]
    return [o for o in found if o]


def _meson_executable(file: str, args: list[Token]) -> list[Output | None]:
    """``executable('name', ...)`` writes ``name`` (and ``name.exe``) into the build directory (#2113).

    A name that is not one literal string is skipped, and so is a call with a ``name_prefix`` or ``name_suffix``: the
    file is then ``<prefix>name.<suffix>``, which this reader does not work out.
    """
    if any(len(p) > 1 and p[0][0] in ("name_prefix", "name_suffix") and p[1][0] == ":" for p in _pieces(args)):
        return []
    name = _str(args[0]) if args and (len(args) == 1 or args[1][0] == ",") else None
    return [_output(file, n, args[0][1], "executable", name) for n in (name, f"{name}.exe")] if name else []


def _meson_extension(file: str, args: list[Token]) -> list[Output | None]:
    """``extension_module('m', 'src/m.pyx', ...)`` has Meson write ``m.pyx.c`` for each literal ``.pyx`` source (#1735).

    The name is the source's file name with ``.c`` added: Meson's Cython step keeps the ``.pyx``. ``override_options:
    ['cython_language=cpp']`` makes it ``.cpp``. A source that is a variable, a call or a concatenation (``['a.pyx'] + x``) is skipped, and so is any other suffix.
    """
    pieces = _pieces(args)
    options = next((p[2:] for p in pieces if len(p) > 2 and p[0][0] == "override_options" and p[1][0] == ":"), [])
    suffix = ".cpp" if any(_str(s) == "cython_language=cpp" for s in _strings(options)) else ".c"
    name = _str(args[0]) if args and (len(args) == 1 or args[1][0] == ",") else None
    sources = [(posixpath.basename(str(_str(s))), s[1]) for p in pieces[1:] for s in _strings(p)]
    return [_output(file, base + suffix, line, "extension_module", name or "") for base, line in sources if base.endswith(".pyx") and base != ".pyx"]


def _unescaped(text: str | None) -> str | None:
    """``text`` of a Meson string with its escape sequences decoded; ``None`` for ``None`` and for an escape that names no character."""
    if text is None:
        return None
    try:
        return _MESON_ESCAPE.sub(lambda m: m.group().encode("utf-8", "strict").decode("unicode_escape"), text)
    except UnicodeError:
        return None


def meson_extension_names(text: str) -> list[str | None]:
    """The module name of each ``extension_module('<name>', ...)`` call of a Meson file, ``None`` for one that is not one literal string (#2132)."""
    toks = _tokens(_MESON_TOKEN, text, set())
    return [_unescaped(_str(toks[i + 2])) if toks[i + 3][0] in (",", ")") else None
            for i in range(len(toks) - 3) if toks[i][0] == "extension_module" and toks[i + 1][0] == "("]


def _cmake_commands(text: str) -> list[tuple[str, list[Token]]]:
    """``(name, arguments)`` of each command call, the name in lower case; an argument in a nested ``(`` is left out.

    An unquoted argument ``a;b`` is the two arguments ``a`` and ``b``, as CMake expands it; a quoted or bracket argument stays one.
    """
    toks = _tokens(_CMAKE_TOKEN, text)
    calls: list[tuple[str, list[Token]]] = []
    top = 0  # the depth of the parentheses open before this token: a name inside another command's `(` is its argument
    for i, (tok, _) in enumerate(toks[:-1]):  # mutation-ok[bump-int]: a name at the second-to-last token is followed by a `(` that ends the file, a call with no arguments
        if tok in ("(", ")"):
            top = max(0, top + (1 if tok == "(" else -1))
            continue
        if top or toks[i + 1][0] != "(":
            continue
        if tok[:1] == '"':
            continue  # mutation-ok[delete-statement]: a quoted string read as a command name matches no command; the skip only saves its argument scan
        depth, args = 0, []
        for j in range(i + 1, len(toks)):  # by index: a slice of the rest copies it for every command
            arg, line = toks[j]
            if arg in ("(", ")"):
                depth += 1 if arg == "(" else -1
                if depth == 0:
                    break
            elif depth == 1:
                quoted = arg[:1] == '"' or _CMAKE_BRACKET.fullmatch(arg)
                args += [(a, line) for a in ([_cmake_arg(arg)] if quoted else _cmake_list(arg)) if quoted or a]  # an unquoted `a;b` is two arguments; an empty quoted one stays
        calls.append((tok.lower(), args))
    return calls


def _cmake_list(arg: str) -> list[str]:
    """The elements of an unquoted argument: it splits at each ``;`` that is not escaped and not between a balanced ``[`` and ``]``, as CMake expands a list.

    A ``[`` that no ``]`` closes does not hold a ``;``, so such an argument splits at every unescaped ``;``.
    """
    parts, depth, start = [], 0, 0
    for m in re.finditer(r"\\[\s\S]|[\[\];]", arg):
        c = m.group()
        if c == "[":
            depth += 1
        elif c == "]":
            depth = max(0, depth - 1)
        elif c == ";" and depth == 0:
            parts.append(arg[start:m.start()])
            start = m.end()
    if depth:
        return _CMAKE_LIST_SEPARATOR.split(arg)
    return parts + [arg[start:]]


def _cmake_arg(tok: str) -> str:
    """The text of a quoted argument or of a bracket argument (``[=[...]=]``); any other token as written.

    A quoted argument loses its backslash-newline (a line continuation). CMake expands no variable in a bracket
    argument, so its ``$`` is escaped (``\\$``): a ``${CMAKE_CURRENT_BINARY_DIR}`` there is no directory (:func:`_cmake_path`).
    """
    bracket = _CMAKE_BRACKET.fullmatch(tok)
    if bracket:
        return bracket.group(2).replace("$", "\\$")
    return _CMAKE_CONTINUATION.sub("", tok[1:-1]) if tok[:1] == '"' else tok


def _source_root(files: Any, file: str) -> str | None:
    """The directory ``${CMAKE_SOURCE_DIR}`` is for ``file``: the highest directory above it that holds a ``CMakeLists.txt``.

    ``None`` when no directory from ``file``'s up to the repository root holds one (a module outside any project).
    """
    parts = posixpath.dirname(file).split("/") if posixpath.dirname(file) else []
    return next((d for d in ("/".join(parts[:n]) for n in range(len(parts) + 1)) if posixpath.join(d, "CMakeLists.txt") in files), None)


def _cmake_path(file: str, arg: str, root: str | None) -> str:
    """``arg`` with a leading ``${CMAKE_*_DIR}`` made relative to the directory of ``file``; any other ``${...}`` stays.

    ``CMAKE_CURRENT_SOURCE_DIR`` and ``CMAKE_CURRENT_BINARY_DIR`` are the directory of ``file``, ``CMAKE_SOURCE_DIR`` and
    ``CMAKE_BINARY_DIR`` the source root ``root`` (:func:`_source_root`); without one the name is left as written.
    """
    m = _CMAKE_DIR.match(arg)
    if not m:
        return arg
    rest = arg[m.end():]
    if m.group(1) or root is None or not rest:
        return rest
    return posixpath.relpath(posixpath.normpath(posixpath.join(root, rest)), posixpath.dirname(file) or ".")


def _cmake_output(file: str, arg: str, line: int, kind: str, root: str | None, target: str = "") -> Output | None:
    """The output ``arg`` of a CMake command in ``file``.

    The directory of a name in a ``.cmake`` module is the one of the file that includes it, which the module does not
    say: unless the name starts with ``${CMAKE_SOURCE_DIR}`` or ``${CMAKE_BINARY_DIR}`` and a source root is known, it
    keeps its last segment only.
    """
    top = _CMAKE_DIR.match(arg)
    return _output(file, _cmake_path(file, arg, root), line, kind, target,
                   exact=not file.endswith(".cmake") or bool(top and not top.group(1) and root is not None))


def _renamed(commands: list[tuple[str, list[Token]]]) -> set[str]:
    """The targets a ``set_target_properties`` or ``set_property(TARGET ...)`` of the file gives another file name or directory.

    The properties are ``MACOSX_BUNDLE`` (the executable moves into ``<name>.app``), ``OUTPUT_NAME``, ``RUNTIME_OUTPUT_NAME``, ``RUNTIME_OUTPUT_DIRECTORY``, ``PREFIX``, ``SUFFIX``, and the
    ``<CONFIG>_POSTFIX``, ``OUTPUT_NAME_<CONFIG>``, ``RUNTIME_OUTPUT_NAME_<CONFIG>`` and ``RUNTIME_OUTPUT_DIRECTORY_<CONFIG>`` of a configuration.
    """
    renamed: set[str] = set()
    for name, args in commands:
        words = [a for a, _ in args]
        if name == "set_target_properties" and "PROPERTIES" in words:
            at = words.index("PROPERTIES")
            targets, props = words[:at], words[at + 1::2]
        elif name == "set_property" and words[:1] == ["TARGET"] and "PROPERTY" in words:
            at = words.index("PROPERTY")
            targets, props = [w for w in words[1:at] if w not in ("APPEND", "APPEND_STRING")], words[at + 1:at + 2]
        else:
            continue
        if any(p in ("OUTPUT_NAME", "RUNTIME_OUTPUT_NAME", "RUNTIME_OUTPUT_DIRECTORY", "PREFIX", "SUFFIX", "MACOSX_BUNDLE") or p.endswith("_POSTFIX")
               or p.startswith(("OUTPUT_NAME_", "RUNTIME_OUTPUT_NAME_", "RUNTIME_OUTPUT_DIRECTORY_")) for p in props):
            renamed.update(targets)
    return renamed


def _sets_executable_location(text: str) -> bool:
    """Whether ``text`` gives ``CMAKE_RUNTIME_OUTPUT_DIRECTORY``, ``CMAKE_EXECUTABLE_SUFFIX`` or the ``_<CONFIG>`` or ``_<LANG>`` form of either a non-empty value, which every later target takes as its output directory or file suffix.

    ``set(CMAKE_RUNTIME_OUTPUT_DIRECTORY)`` unsets it, an empty value leaves the default, and another variable whose name begins with it is not it.
    """
    return ("CMAKE_RUNTIME_OUTPUT_DIRECTORY" in text or "CMAKE_EXECUTABLE_SUFFIX" in text) and any(
        name == "set" and len(args) > 1 and re.fullmatch(r"CMAKE_(RUNTIME_OUTPUT_DIRECTORY|EXECUTABLE_SUFFIX)(_[A-Z0-9_]+)?", args[0][0]) is not None and args[1][0] != ""
        for name, args in _cmake_commands(text))


def _cmake_executable(file: str, args: list[Token], root: str | None) -> list[Output | None]:
    """``add_executable(<name> ...)`` writes ``<name>`` (and ``<name>.exe``) into the build directory (#2113).

    An ``IMPORTED`` or ``ALIAS`` target builds nothing, a ``MACOSX_BUNDLE`` target is written inside ``<name>.app`` instead, and a
    name with ``${...}`` or ``$<...>`` is skipped by ``_output``.
    """
    if not args or (len(args) > 1 and args[1][0] in ("IMPORTED", "ALIAS")) or any(a == "MACOSX_BUNDLE" for a, _ in args[1:]):
        return []
    name, line = args[0]
    return [_cmake_output(file, n, line, "add_executable", root, name) for n in (name, f"{name}.exe")]


def _cmake(file: str, text: str, root: str | None, relocated: bool = False) -> list[Output]:
    """The outputs of a CMake file; ``relocated`` (a ``set(CMAKE_RUNTIME_OUTPUT_DIRECTORY ...)`` or ``set(CMAKE_EXECUTABLE_SUFFIX ...)`` in the tree) leaves its executables out."""
    found: list[Output | None] = []
    commands = _cmake_commands(text)
    renamed = _renamed(commands)
    for name, args in commands:
        if name == "add_custom_command" and args[:1] and args[0][0] == "OUTPUT":
            rest = args[1:]
            for arg, line in rest[:next((j for j, (a, _) in enumerate(rest) if a in _CMAKE_KEYWORDS), len(rest))]:
                found.append(_cmake_output(file, arg, line, name, root))
        elif name == "configure_file" and len(args) >= 2:
            dest = args[1][0] + (posixpath.basename(args[0][0]) if args[1][0].endswith("/") else "")  # a directory: the input's name
            found.append(_cmake_output(file, dest, args[1][1], name, root))
        elif name == "add_executable" and not relocated and not (args and args[0][0] in renamed):
            found += _cmake_executable(file, args, root)
    return [o for o in found if o]


def _bazel(scan: Any, file: str, build_names: BuildNames) -> list[Output]:
    def read() -> tuple[set[str], dict[str, int]]:
        lines: dict[str, int] = {}
        return build_names(scan.text(file), outputs_only=True, lines=lines)[0], lines

    names, lines = scan.cached(f"bazel_outs:{file}", read)
    found = [_output(file, n, lines[n], "outs") for n in sorted(names)]
    return [o for o in found if o]


_PYPROJECT_TABLES = (  # (the table's keys, its string keys that name a generated file); scikit-build's `generate` is an array of tables
    (("tool", "scikit-build", "generate"), ("path",)),
    (("tool", "setuptools_scm"), ("version_file", "write_to")),
    (("tool", "hatch", "build", "hooks", "vcs"), ("version-file",)),
)


def _tables(data: Any, keys: tuple[str, ...]) -> list[dict[str, Any]]:
    """The tables at ``keys``: each table of an array of tables when the last key is ``generate``, the one table otherwise; none for a value of any other shape, an array with an element that is no table included."""
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    if keys[-1] == "generate":
        return list(data) if isinstance(data, list) and all(isinstance(t, dict) for t in data) else []
    return [data] if isinstance(data, dict) else []


def _pyproject_line(lines: list[str], header: str, key: str, value: str) -> int:
    """The line of ``key = "value"`` under the table ``header`` of a ``pyproject.toml``, by a plain text search.

    ``tomllib`` gives no line. When no table of that name holds the key and value (a dotted key, an inline table, an
    escaped value), it is the first line that spells the value in quotes, else the table's header line, else line 1.
    """
    quoted = (f'"{value}"', f"'{value}'")
    head = re.compile(rf"\s*\[\[?\s*{re.escape(header)}\s*\]\]?\s*(#.*)?$")
    inside = False
    for n, line in enumerate(lines, 1):
        if line.lstrip().startswith("["):
            inside = bool(head.match(line))
        elif inside and re.match(rf"\s*{re.escape(key)}\s*=", line) and any(q in line for q in quoted):
            return n
    anywhere = next((n for n, line in enumerate(lines, 1) if any(q in line for q in quoted)), 0)
    return anywhere or next((n for n, line in enumerate(lines, 1) if head.match(line)), 1)


def _pyproject(text: str) -> list[Output]:
    """The files the root ``pyproject.toml`` declares as generated (#2105), whatever ``build-backend`` names.

    A rule is ``pyproject.toml:6 (`[[tool.scikit-build.generate]]` path)``.
    """
    try:
        data = tomllib.loads(text)
    except (ValueError, RecursionError):  # the scanned tree is untrusted: a deep nesting or an integer of thousands of digits (a plain ValueError; TOMLDecodeError is one too) must not stop the scan
        return []
    lines = text.splitlines()
    found: list[Output] = []
    for keys, names in _PYPROJECT_TABLES:
        header = ".".join(keys)
        shown = f"[[{header}]]" if keys[-1] == "generate" else f"[{header}]"
        for table in _tables(data, keys):
            for key in names:
                path = table.get(key)
                out = _output("pyproject.toml", path, _pyproject_line(lines, header, key, path), key) if isinstance(path, str) else None
                if out:
                    found.append(dataclasses.replace(out, label=f"pyproject.toml:{out.line} (`{shown}` {key})"))
    return found


def outputs(scan: Any, build_names: BuildNames) -> tuple[dict[str, Output], dict[str, Output]]:
    """The declared outputs of the snapshot ``scan`` holds, by name and by path relative to the build directory.

    The first declaration in path order wins a name or a path that two build files declare. ``build_names`` is the
    Bazel reader of ``adapters``, which imports core and so cannot be imported here.
    """
    def read() -> tuple[dict[str, Output], dict[str, Output]]:
        build = [f for f in sorted(scan.files) if (posixpath.basename(f) in BUILD_FILES or f.endswith(".cmake"))
                 and not (posixpath.basename(f) == "BUILD" and f"{f}.bazel" in scan.file_set)]  # Bazel reads BUILD.bazel, not the BUILD beside it
        scan.preload(build)
        by_name: dict[str, Output] = {}
        by_path: dict[str, Output] = {}
        found: list[Output] = []
        relocated = any(_sets_executable_location(scan.text(f)) for f in build if posixpath.basename(f) not in ("meson.build", "BUILD", "BUILD.bazel"))
        for f in build:
            base = posixpath.basename(f)
            found += _meson(f, scan.text(f)) if base == "meson.build" else _bazel(scan, f, build_names) if base in ("BUILD", "BUILD.bazel") \
                else _cmake(f, scan.text(f), _source_root(scan.file_set, f), relocated)
        for o in found + _pyproject(scan.text("pyproject.toml")):
            by_name.setdefault(o.name, o)
            by_path.setdefault(o.path, o)  # an output with no known path is under "", which no claim has
        return by_name, by_path
    return scan.cached("generated_outputs", read)


def _template_rule(scan: Any, paths: list[str]) -> str:
    """``include/cfg/config.h.in (`template`)`` for the first of ``paths`` whose ``<path>.in`` the tree tracks, else ``""`` (#1733).

    A template is the evidence that a build writes the path from it, also when no build file spells the output.
    """
    return next((f"{p}.in (`template`)" for p in paths if f"{p}.in" in scan.file_set), "")


BUILD_DIRS = ("build", "_build", "builddir", "out")  # the build directory of a path with no ignored leading directory (#2121)


def _below_build_dir(scan: Any, base: str, path: str) -> str:
    """``path``, which starts with the directory ``base``, without the build directory right below ``base``, or ``""`` when it has none (#2121).

    The directory is the first segment below ``base`` when a tracked ``.gitignore`` ignores it (not the path itself) and the
    tree holds no such directory, else when it is one of :data:`BUILD_DIRS` and the tree does not hold it, a link
    to a directory included. An ignored directory deeper down (``gen/`` ignores ``build/gen``) is no build directory. What is left stays below ``base``, where the build file of that directory declares its outputs.
    A path that is only that directory has nothing left to name an output.
    """
    if base and not path.startswith(base + "/"):
        return ""
    under = path[len(base) + 1:] if base else path
    found, first = scan.gitignore().ignored_at(path, False), under.split("/")[0]  # mutation-ok[flip-bool]: the flag reads only the last segment, and a match there is dropped by `found[1] != path`
    head = found[1] if found and found[1] != path and found[1] == posixpath.join(base, first) else ""  # mutation-ok[drop-clause]: a `found[1]` equal to `path` leaves `rest` empty below, whichever way `head` goes, so the result is "" with or without `!= path`
    if head and scan._is_dir(head):  # mutation-ok[drop-clause]: an empty head is "" again after the reset, so `head and` only skips the lookup
        head = ""
    head = head or (posixpath.join(base, first) if first in BUILD_DIRS and not scan._is_dir(posixpath.join(base, first)) else "")
    rest = path[len(head) + 1:] if head and path.startswith(head + "/") else ""  # mutation-ok[drop-clause]: `head` is `path` or a directory prefix of it, so without the `startswith` test `rest` is "" for `head == path` too
    return posixpath.join(base, rest) if rest else ""


def rule_for(scan: Any, build_names: BuildNames, paths: list[str], bare: str) -> str:
    """The build rule that declares ``bare`` (a name alone) or one of ``paths`` as an output, or ``""``.

    A path is also read without the build directory right below the directory it is tried from (:func:`_below_build_dir`):
    ``build/tests/toy_tests`` is the output ``tests/toy_tests`` of the build, and ``sub/build/gen.h`` of a claim in ``sub/AGENTS.md`` the output ``sub/gen.h``. A declared output wins; failing that, a tracked ``<path>.in`` is the rule (:func:`_template_rule`).
    """
    by_name, by_path = outputs(scan, build_names)
    if bare and bare in by_name:
        return by_name[bare].rule()
    below = [b for p in paths for base in getattr(scan, "bases", [""]) if (b := _below_build_dir(scan, base, p))]
    return next((by_path[p].rule() for p in [*paths, *below] if p in by_path), "") or _template_rule(scan, paths)


def settle(scan: Any, build_names: BuildNames, paths: list[str], bare: str, why: str,
           status: str, ignore_text: str, is_dir: bool = False) -> tuple[str, str]:
    """Status and reason of a path the tree lacks: ``unresolved`` with the ``.gitignore`` rule (``ignore_text``) and the build rule.

    A ``fail`` is lifted by a ``.gitignore`` rule, by a build rule that declares the path itself (equal to the output's
    path relative to the build directory, also below a leading build directory: :func:`rule_for`), or by a tracked ``<path>.in`` template (#1733); any other path under a
    directory the tree holds is a rename, whatever the build writes there. A directory claim (``is_dir``) is never settled by a build rule: each output it reads is a file.
    """
    built = "" if is_dir else rule_for(scan, build_names, paths, bare)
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
