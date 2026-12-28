# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The extension modules the build files of a tree declare (#2132), contract §8, the dotted-name paragraph."""

from __future__ import annotations

import pytest

from dokimi.repos.l0.core import Scan
from dokimi.repos.l0.extension_rules import ExtensionRules, extension_rules
from dokimi.repos.source import WorkTree


def _rules(tmp_path, files: dict[str, str]) -> ExtensionRules:
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    return extension_rules(Scan(WorkTree(tmp_path), frozenset()))


@pytest.mark.parametrize(("path", "text"), [
    ("setup.py", 'setup(ext_modules=cythonize([Extension("pkg._ext", ["a.c"])]))\n'),
    ("tools/build.py", 'setuptools.Extension(name="pkg._ext", sources=[])\n'),
    ("setup.py", 'Pybind11Extension("pkg._ext", ["a.cpp"])\n'),
    ("setup.py", '\ufeffExtension("pkg._ext", ["a.c"])\n'),
    ("build_ffi.py", 'ffibuilder.set_source("pkg._ext", "int x;")\n'),
    ("pyproject.toml", '[[tool.setuptools.ext-modules]]\nname = "pkg._ext"\nsources = ["a.c"]\n'),
    ("pyproject.toml", '[tool.maturin]\nmodule-name = "pkg._ext"\n'),
    ("setup.cfg", "[metadata]\nname = pkg\n[extension=pkg._ext]\nsources = a.c\n"),
], ids=["extension", "keyword-in-helper", "subclass", "byte-order-mark", "cffi", "setuptools-table", "maturin", "setup-cfg"])
def test_a_rule_that_names_the_whole_module_declares_its_dotted_name(tmp_path, path, text):
    assert _rules(tmp_path, {path: text}) == ExtensionRules(dotted={"pkg._ext"})


@pytest.mark.parametrize(("path", "text"), [
    ("pkg/setup.py", 'config.add_extension("_ext", sources=["a.c"])\n'),
    ("pkg/meson.build", "py.extension_module('_ext', 'a.c', subdir: 'pkg')\n"),
    ("meson.build", "extension_module('_ext')\n"),
    ("CMakeLists.txt", "pybind11_add_module(_ext a.cpp)\n"),
    ("cmake/ext.cmake", "Python_add_library(_ext MODULE a.c)\n"),
    ("CMakeLists.txt", "add_cython_target(_ext CXX)\n"),
    ("CMakeLists.txt", "add_library(_ext MODULE a.c)\n"),
    ("CMakeLists.txt", 'set_target_properties(core PROPERTIES PREFIX "" OUTPUT_NAME "_ext")\n'),
    ("CMakeLists.txt", "set_property(TARGET core PROPERTY OUTPUT_NAME _ext)\n"),
    ("CMakeLists.txt", 'set_target_properties(core PROPERTIES OUTPUT_NAME "\\_ext")\n'),
    ("CMakeLists.txt", "set_property(TARGET core other APPEND PROPERTY OUTPUT_NAME _ext)\n"),
    ("CMakeLists.txt", "set_target_properties(core PROPERTIES ${COMMON_PROPERTIES} OUTPUT_NAME _ext)\n"),
    ("CMakeLists.txt", "set_property(TARGET core PROPERTY OUTPUT_NAME _ext extra)\n"),
], ids=["numpy-distutils", "meson-method", "meson-one-argument", "pybind11", "find-python", "cython-target", "module-library", "output-name", "output-name-property", "output-name-escaped",
        "output-name-of-targets", "output-name-after-a-list-variable", "output-name-first-value"])
def test_a_rule_that_names_the_last_part_declares_a_bare_name(tmp_path, path, text):
    assert _rules(tmp_path, {path: text}) == ExtensionRules(bare={"_ext"})


@pytest.mark.parametrize(("spelled", "name"), [
    (r"\x5fext", "_ext"), (r"\137ext", "_ext"), (r"\u005fext", "_ext"), (r"\U0000005fext", "_ext"), (r"\N{LOW LINE}ext", "_ext"),
    (r"a\\x5f", r"a\x5f"), (r"a\'b", "a'b"), (r"a\tb", "a\tb"), (r"a\qb", r"a\qb"),
], ids=["hex", "octal", "short-unicode", "long-unicode", "named", "escaped-backslash", "quote", "tab", "no-escape"])
def test_a_meson_name_is_read_with_its_escapes_decoded(tmp_path, spelled, name):
    assert _rules(tmp_path, {"meson.build": f"py.extension_module('{spelled}', 'a.c')\n"}) == ExtensionRules(bare={name})


def test_ext_package_makes_a_setup_name_a_last_part_too(tmp_path):
    rules = _rules(tmp_path, {"setup.py": 'setup(ext_package="pkg", ext_modules=[Extension("sub._ext", [])])\n'})
    assert rules == ExtensionRules(dotted={"sub._ext"}, bare={"_ext"})


@pytest.mark.parametrize("options", [
    'options = {"ext_package": "pkg"}\n',
    'options = {}\noptions["ext_package"] = "pkg"\n',
    'options = {}\noptions.setdefault("ext_package", "pkg")\n',
], ids=["dict-key", "subscript", "setdefault"])
def test_ext_package_given_as_an_option_key_makes_a_name_a_last_part(tmp_path, options):
    rules = _rules(tmp_path, {"setup.py": f'{options}setup(ext_modules=[Extension("sub._ext", [])], **options)\n'})
    assert rules == ExtensionRules(dotted={"sub._ext"}, bare={"_ext"})


@pytest.mark.parametrize("setup", [
    'from tools.build import EXTS\nsetup(ext_package="pkg", ext_modules=EXTS)\n',
    'setup(ext_package="pkg", ext_modules=[Extension("two._two", [])])\n',
], ids=["setup-without-a-rule", "setup-with-a-rule"])
def test_ext_package_of_a_setup_py_covers_the_extensions_a_helper_builds(tmp_path, setup):
    rules = _rules(tmp_path, {"tools/build.py": 'EXTS = [Extension("sub._ext", [])]\n', "setup.py": setup})
    assert "_ext" in rules.bare


def test_ext_package_of_a_file_that_is_no_setup_py_covers_its_own_extensions_alone(tmp_path):
    files = {"a.py": 'Extension("one._one", [])\n', "b.py": 'setup(ext_package="pkg", ext_modules=[Extension("two._two", [])])\n'}
    assert _rules(tmp_path, files) == ExtensionRules(dotted={"one._one", "two._two"}, bare={"_two"})


@pytest.mark.parametrize("mention", [
    "# ext_package is not used\n",
    '"""ext_package is not used."""\n',
    'print("set no ext_package")\n',
    "ext_package = None\n",
    '"""ext_package"""\n',
    'print("ext_package")\n',
    'KEYS = ["ext_package"]\n',
    'OPTIONS = {"name": "ext_package"}\n',
    'log.debug("ext_package")\n',
    'OPTIONS.setdefault("name", "ext_package")\n',
    "OPTIONS = {KEY: 1, **more}\n",
], ids=["comment", "docstring", "message", "variable", "exact-docstring", "exact-message", "list-item", "dict-value", "method-argument", "setdefault-value", "keys-that-are-no-string"])
def test_a_mention_of_ext_package_that_passes_none_leaves_a_name_whole(tmp_path, mention):
    assert _rules(tmp_path, {"setup.py": f'{mention}Extension("other._ext", [])\n'}) == ExtensionRules(dotted={"other._ext"})


@pytest.mark.parametrize(("path", "text"), [
    ("setup.py", 'Extension(f"{PKG}._ext", [])\n'),
    ("setup.py", "[Extension(name, []) for name in NAMES]\n"),
    ("setup.py", "Extension(*args)\n"),
    ("setup.py", "Extension(**options)\n"),
    ("setup.py", "Extension(1, [])\n"),
    ("setup.py", 'print "python 2"\nExtension("pkg._ext", [])\n'),
    ("tools/build.py", "from setuptools import Extension\nExtension(name, [])\n"),
    ("setup.py", 'print "building _ext"\n'),
    ("tools/build.py", 'from setuptools import setup\nprint "building _ext"\nsetup(**options)\n'),
    ("meson.build", "py.extension_module(name, 'a.c')\n"),
    ("meson.build", "py.extension_module('_ext' + suffix, 'a.c')\n"),
    ("meson.build", "py.extension_module('\\U00110000', 'a.c')\n"),
    ("meson.build", "py.extension_module('\\N{NO SUCH NAME}', 'a.c')\n"),
    ("CMakeLists.txt", "pybind11_add_module(${target} a.cpp)\n"),
    ("CMakeLists.txt", "pybind11_add_module(@target@ a.cpp)\n"),
    ("CMakeLists.txt", 'set_target_properties(core PROPERTIES OUTPUT_NAME "${module_name}")\n'),
    ("CMakeLists.txt", "set_property(TARGET core PROPERTY OUTPUT_NAME ${module_name})\n"),
    ("CMakeLists.txt", "set_target_properties(core PROPERTIES OUTPUT_NAME @module_name@)\n"),
], ids=["f-string", "loop", "star-args", "keywords", "number", "syntax-error", "helper", "setup-syntax-error-without-a-rule", "helper-syntax-error-without-a-rule", "meson-variable", "meson-sum", "meson-no-such-code-point", "meson-no-such-character", "cmake-variable", "cmake-template",
        "output-name-variable", "output-name-property-variable", "output-name-template"])
def test_a_rule_whose_name_is_no_literal_leaves_its_build_file_unread(tmp_path, path, text):
    assert _rules(tmp_path, {path: text}) == ExtensionRules(unread=[path])


@pytest.mark.parametrize(("files", "unread"), [
    ({"tools/build.py": "from setuptools import Extension\n\n\ndef ext(name):\n    return Extension(name, [])\n", "setup.py": 'ext("pkg._ext")\n'}, ["tools/build.py", "setup.py"]),
    ({"cmake/ext.cmake": "function(add_ext name)\n  pybind11_add_module(${name})\nendfunction()\n", "pkg/CMakeLists.txt": "add_ext(_ext)\n"}, ["cmake/ext.cmake", "pkg/CMakeLists.txt"]),
], ids=["python", "cmake"])
def test_the_files_that_may_name_a_computed_extension_are_those_of_its_build_system(tmp_path, files, unread):
    assert _rules(tmp_path, {**files, "meson.build": "project('x')\n"}) == ExtensionRules(unread=unread)


@pytest.mark.parametrize("build_import", [
    "from Cython.Distutils import Extension",
    "from setuptools_rust import RustExtension as Extension",
    "from pythran.dist import PythranExtension as Extension",
], ids=["cython-distutils", "setuptools-rust", "pythran"])
def test_a_helper_of_any_build_import_with_a_computed_name_leaves_it_and_setup_py_unread(tmp_path, build_import):
    files = {"tools/build.py": f"{build_import}\n\n\ndef make(name):\n    return Extension(name, [])\n", "setup.py": 'make("pkg._ext")\n'}
    assert _rules(tmp_path, files) == ExtensionRules(unread=["tools/build.py", "setup.py"])


@pytest.mark.parametrize(("path", "text"), [
    ("templates.py", "env.add(FooExtension(env))\n"),
    ("setup.py", "class CMakeExtension(Extension):\n    pass\n"),
    ("setup.py", '# Extension("pkg._ext", [])\n'),
    ("notes.txt", 'Extension("pkg._ext", [])\n'),
    ("tools/report.py", 'print "python 2"\n'),
    ("notes.txt","py.extension_module('_ext', 'a.c')\npybind11_add_module(_ext a.cpp)\n"),
    ("meson.build", "x = extension_module\ny = '_ext'\n"),
    ("meson.build", "# extension_module('_ext', 'a.c')\n"),
    ("CMakeLists.txt", "add_library(_ext SHARED a.c)\nadd_executable(_ext a.c)\npybind11_add_module()\n"),
    ("CMakeLists.txt", "message(OUTPUT_NAME _ext)\n"),
    ("CMakeLists.txt", "set_property(TARGET core PROPERTY COMPILE_DEFINITIONS OUTPUT_NAME _ext)\n"),
    ("CMakeLists.txt", "set_property(SOURCE a.c PROPERTY OUTPUT_NAME _ext)\n"),
    ("CMakeLists.txt", "set_property(TARGET core OUTPUT_NAME _ext)\n"),
    ("CMakeLists.txt", "set_target_properties(core PROPERTIES FOLDER OUTPUT_NAME _ext bar)\n"),
    ("CMakeLists.txt", "set_target_properties(core OUTPUT_NAME _ext)\n"),
    ("CMakeLists.txt", "set_source_files_properties(a.c PROPERTIES OUTPUT_NAME _ext)\n"),
    ("CMakeLists.txt", "define_property(TARGET PROPERTY OUTPUT_NAME _ext)\n"),
    ("CMakeLists.txt", "set_target_properties(${targets} PROPERTIES FOLDER OUTPUT_NAME _ext bar)\n"),
    ("CMakeLists.txt", "set_target_properties(core PROPERTIES ${config}_POSTFIX OUTPUT_NAME _ext bar)\n"),
    ("CMakeLists.txt", "set_target_properties(core PROPERTIES DEBUG_${suffix} OUTPUT_NAME _ext bar)\n"),
    ("pyproject.toml", "[tool.maturin\n"),
    ("pyproject.toml", "tool = 1\n"),
    ("pyproject.toml", '[tool]\nmaturin = "x"\n[tool.setuptools]\next-modules = 1\n'),
    ("pyproject.toml", '[tool.maturin]\nmodule-name = 1\n[tool.setuptools]\next-modules = [1, {name = 2}, {sources = []}]\n'),
    ("pyproject.toml", "x = " + "[" * 5000 + "\n"),
    ("pyproject.toml", "x = " + "1" * 5000 + "\n"),
], ids=["other-class", "class-definition", "python-comment", "doc", "unparsed-file-that-is-no-build-file", "doc-of-meson-and-cmake", "meson-name", "meson-comment", "cmake-other-targets", "cmake-other-command",
        "output-name-as-another-property-value", "output-name-of-a-source", "set-property-without-property", "output-name-as-a-value", "set-target-properties-without-properties",
        "property-of-source-files", "define-property", "target-list-variable", "name-that-starts-with-a-variable", "name-that-ends-with-a-variable",
        "not-toml", "tool-no-table", "tables-of-another-shape", "values-of-another-shape", "deep", "digits"])
def test_a_file_that_declares_no_extension_gives_no_rule(tmp_path, path, text):
    assert _rules(tmp_path, {path: text}) == ExtensionRules()


@pytest.mark.parametrize(("dotted", "bare", "declared"), [
    ({"pkg.sub._ext"}, set(), True), ({"sub._ext"}, set(), True), ({"src.pkg.sub._ext"}, set(), True),
    ({"_ext"}, set(), False), ({"other.sub._ext"}, set(), False), ({"ub._ext"}, set(), False), (set(), {"_ext"}, True), (set(), {"sub"}, False),
], ids=["package", "as-claimed", "whole-path", "top-level", "other-package", "part-of-a-word", "bare", "another-bare"])
def test_a_declared_name_lies_between_the_claimed_name_and_the_path_from_the_root(dotted, bare, declared):
    assert ExtensionRules(dotted=dotted, bare=bare).declare("src.pkg.sub._ext", "sub._ext") is declared


def test_the_build_files_are_read_once_per_scan(tmp_path):
    (tmp_path / "setup.py").write_text('Extension("pkg._ext", [])\n', encoding="utf-8")
    scan = Scan(WorkTree(tmp_path), frozenset())
    assert extension_rules(scan) is extension_rules(scan)
