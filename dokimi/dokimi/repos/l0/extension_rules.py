# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The extension modules the build files of a tree declare, for a module part ``pkg._ext`` the tree only builds (#2132), contract §8.

A rule that names the whole module (``Extension("pkg._ext", ...)`` and any other ``*Extension(...)`` call, cffi's ``set_source``, a
``pyproject.toml`` table of setuptools or maturin, a ``setup.cfg`` section) declares that dotted name; one that names its last part only
(numpy.distutils' ``add_extension``, Meson's ``extension_module``, the CMake commands of :data:`_CMAKE_RULES`) declares a bare name.
"""

from __future__ import annotations

import ast
import posixpath
import re
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .generated import _cmake_commands, meson_extension_names

if TYPE_CHECKING:
    from .core import Scan

_CMAKE_RULES = frozenset({"python_add_library", "python2_add_library", "python3_add_library", "python_add_module", "pybind11_add_module",
                          "nanobind_add_module", "add_cython_target", "add_python_extension", "python_extension_module"})
_CMAKE_ESCAPE = re.compile(r"\\([^A-Za-z0-9])")
_PY_RULE = re.compile(r"Extension\b|\badd_extension\b|\bset_source\b")
_PY_BUILD = re.compile(r"\b(?:setuptools(?:_\w+)?|distutils|Cython|cythonize|pythran|cpp_extension|setup_helpers|skbuild|cffi)\b")  # a `*Extension(name)` call of a file with none of these may be any class, such as a Jinja extension
_CFG_SECTION = re.compile(r"^\[extension[ \t]*[:=][ \t]*([\w.]+)[ \t]*\]", re.MULTILINE)


@dataclass
class ExtensionRules:
    """The names the rules declare (``dotted`` whole, ``bare`` the last part), and per kind of build file those of a kind in which a rule's name is no literal (``unread``)."""

    dotted: set[str] = field(default_factory=set)
    bare: set[str] = field(default_factory=set)
    unread: list[str] = field(default_factory=list)

    def declare(self, module: str, name: str) -> bool:
        """Whether a rule declares ``module`` (``src.pkg.sub._ext``, the path from the root), which the claim calls ``name`` (``sub._ext``): a dotted name between the two, or the bare last part."""
        parts = module.split(".")
        spelled = {".".join(parts[i:]) for i in range(len(parts) - name.count("."))}
        return parts[-1] in self.bare or not self.dotted.isdisjoint(spelled)


def extension_rules(scan: Scan) -> ExtensionRules:
    """The rules of the tree's build files, read once per scan."""
    return scan.cached("extension_rules", lambda: _read(scan))


def _read(scan: Scan) -> ExtensionRules:
    rules = ExtensionRules()
    named = {"meson": [f for f in scan.files if posixpath.basename(f) == "meson.build"],
             "cmake": [f for f in scan.files if posixpath.basename(f) == "CMakeLists.txt" or f.endswith(".cmake")]}
    for kind, files in named.items():
        read = _meson if kind == "meson" else _cmake
        names = [n for f in files for n in read(scan.text(f))]
        rules.bare.update(n for n in names if n)
        if None in names:  # a variable is often set, or a wrapper function called, in another file of the build
            rules.unread += files
    _python_files(scan, rules)
    rules.dotted.update(_pyproject(scan.text("pyproject.toml")), _CFG_SECTION.findall(scan.text("setup.cfg")))
    return rules


def _meson(text: str) -> list[str | None]:
    return meson_extension_names(text) if "extension_module" in text else []


def _cmake(text: str) -> Iterator[str | None]:
    """The target of each command that builds an extension module and each ``OUTPUT_NAME`` a target property gives, ``None`` for a computed one."""
    for command, args in _cmake_commands(text):
        words = [a for a, _ in args]
        if words and (command in _CMAKE_RULES or (command == "add_library" and "MODULE" in words[1:2])):
            yield _cmake_name(words[0])
        else:
            yield from map(_cmake_name, _output_names(command, words))


def _output_names(command: str, words: list[str]) -> list[str]:
    """The values a call gives the property ``OUTPUT_NAME``: of the one name after ``PROPERTY`` in ``set_property(TARGET ...)``, or of the name-value pairs after ``PROPERTIES`` in ``set_target_properties``."""
    if command == "set_property" and words[:1] == ["TARGET"] and "PROPERTY" in words:
        at = words.index("PROPERTY")
        return words[at + 2:at + 3] if words[at + 1:at + 2] == ["OUTPUT_NAME"] else []
    if command != "set_target_properties" or "PROPERTIES" not in words:
        return []
    pairs = words[words.index("PROPERTIES") + 1:]
    keys, values = pairs[::2], pairs[1::2]
    if any(k.startswith("${") and k.endswith("}") for k in keys):  # a list variable holds any number of words, so any two neighbours may pair
        keys, values = pairs, pairs[1:]
    return [value for key, value in zip(keys, values, strict=False) if key == "OUTPUT_NAME"]


def _cmake_name(word: str) -> str | None:
    """``word`` without the backslash of an escaped punctuation character (``\\_``), or ``None`` when a variable or a ``configure_file`` template computes it."""
    return None if "$" in word or "@" in word else _CMAKE_ESCAPE.sub(r"\1", word)


def _python_files(scan: Scan, rules: ExtensionRules) -> None:
    computed: list[str] = []
    named: set[str] = set()
    setup_packaged = False
    for f in scan.files:
        if not f.endswith(".py"):
            continue
        setup, text = posixpath.basename(f) == "setup.py", scan.text(f)
        build = setup or _PY_BUILD.search(text) is not None
        if not build and not _PY_RULE.search(text):  # a build file is parsed even with no rule spelled: one `ast` cannot read is unread
            continue  # mutation-ok[delete-statement]: a file that is no build file and spells no rule declares nothing; the skip saves its parse
        dotted, bare, literal, packaged = _python(text)
        rules.dotted |= dotted
        rules.bare |= bare
        if packaged:
            rules.bare |= _last_parts(dotted)
        named |= dotted
        setup_packaged = setup_packaged or (setup and packaged)
        if build and not literal:
            computed.append(f)
    if setup_packaged:  # its `Extension` objects may be built in a helper file
        rules.bare |= _last_parts(named)
    if computed:  # a build helper that builds `Extension(name)` is called with the name from a setup.py
        rules.unread += dict.fromkeys(computed + [f for f in scan.files if posixpath.basename(f) == "setup.py"])


def _last_parts(names: set[str]) -> set[str]:
    return {name.rpartition(".")[2] for name in names}


def _python(text: str) -> tuple[set[str], set[str], bool, bool]:
    """``(dotted, bare, literal, packaged)`` of a Python file: the names its rules declare whole and by their last part, whether each is a literal string (a file ``ast`` cannot read has none that is), and whether it passes ``ext_package``."""
    try:
        tree = ast.parse(text.removeprefix("\ufeff"))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return set(), set(), False, False
    dotted, bare, literal = set(), set(), True
    for node in ast.walk(tree):
        callee = _callee(node)
        if not callee.endswith("Extension") and callee not in ("add_extension", "set_source"):
            continue
        name = _name(node)
        if name is None:
            literal = False
        elif callee == "add_extension":
            bare.add(name.rpartition(".")[2])
        else:
            dotted.add(name)
    return dotted, bare, literal, any(map(_passes_ext_package, ast.walk(tree)))  # `setup(ext_package="pkg")` puts each extension below that package


def _passes_ext_package(node: ast.AST) -> bool:
    """Whether ``node`` is the keyword ``ext_package=``, or has the string ``"ext_package"`` as a key of options: of a dict, a subscript or ``setdefault``."""
    if isinstance(node, ast.keyword):
        return node.arg == "ext_package"
    return any(isinstance(key, ast.Constant) and key.value == "ext_package" for key in _keys(node))


def _keys(node: ast.AST) -> list[Any]:
    """The expressions ``node`` uses as keys, none for any other node."""
    if isinstance(node, ast.Dict):
        return node.keys
    if isinstance(node, ast.Subscript):
        return [node.slice]
    return node.args[:1] if isinstance(node, ast.Call) and _callee(node) == "setdefault" else []  # mutation-ok[drop-clause]: `_callee` is "" for a node that is no call


def _callee(node: ast.AST) -> str:
    """The last name of what the call ``node`` calls (``Extension`` for ``setuptools.Extension(...)``), ``""`` for any other node."""
    func = node.func if isinstance(node, ast.Call) else None
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""


def _name(call: Any) -> str | None:
    """The first argument of ``call`` or its ``name=``, when it is a literal string."""
    given = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "name"), None)
    return given.value if isinstance(given, ast.Constant) and isinstance(given.value, str) else None


def _pyproject(text: str) -> list[str]:
    """The ``name`` of each ``[[tool.setuptools.ext-modules]]`` and the ``module-name`` of ``[tool.maturin]``; a table or value of the wrong shape declares nothing."""
    try:
        tool = _table(tomllib.loads(text), "tool")
    except (ValueError, RecursionError):  # the scanned tree is untrusted: no nesting or number in it may stop the scan
        return []
    modules = _table(tool, "setuptools").get("ext-modules")
    names = [m.get("name") for m in modules if isinstance(m, dict)] if isinstance(modules, list) else []
    return [n for n in (*names, _table(tool, "maturin").get("module-name")) if isinstance(n, str)]


def _table(data: dict[str, Any], key: str) -> dict[str, Any]:
    """The table ``key`` of ``data``, empty when it is missing or no table."""
    value = data.get(key)
    return value if isinstance(value, dict) else {}
