# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2105, #2113, #1734, #1733: the outputs a build declares, read beyond Meson ``custom_target`` and CMake commands.

Each test cites the ``.gitignore`` paragraph of the path claims in ``docs/repo-evaluation-contract.md``, which lists what
the scan reads, and the ``generated`` entry of ``scan.toml``, which settles a claim a rule declares.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from dokimi.cli import build_parser
from dokimi.repos.l0 import generated
from dokimi.repos.l0.generated import GENERATES_IT

PYPROJECT = """[project]
name = "pkg"
dynamic = ["version"]

[[tool.scikit-build.generate]]
path = "pkg/_version.py"
template = '''
__version__ = "${version}"
'''

[tool.setuptools_scm]
version_file = "pkg/_scm_version.py"

[tool.hatch.build.hooks.vcs]
version-file = "pkg/_vcs_version.py"
"""
GUIDE = ("- `pkg/_version.py` is written from the git tag into the install only.\n"
         "- `pkg/_scm_version.py` is written by setuptools-scm.\n- `pkg/_vcs_version.py` is written by hatch-vcs.\n")
RULES = {"pkg/_version.py": "pyproject.toml:6 (`[[tool.scikit-build.generate]]` path)",
         "pkg/_scm_version.py": "pyproject.toml:12 (`[tool.setuptools_scm]` version_file)",
         "pkg/_vcs_version.py": "pyproject.toml:15 (`[tool.hatch.build.hooks.vcs]` version-file)"}


def _run(tmp_path: Path, capsys, files: dict[str, str], toml: str | None = None) -> tuple[int, dict[str, dict[str, Any]]]:
    """The exit code of ``repo scan --fail-on fail`` over ``files`` and its claims by text."""
    for rel, text in {**files, **({".dokimi/scan.toml": toml} if toml else {})}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    args = build_parser().parse_args(["repo", "scan", str(tmp_path), "--fail-on", "fail", "--json"])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, {c["claim"]: c for c in json.loads(capsys.readouterr().out)["data"]["claims"]}


def _status(tmp_path: Path, capsys, files: dict[str, str], claim: str, toml: str | None = None) -> tuple[int, str, str]:
    """Exit code, status and reason of the one claim ``claim`` that ``AGENTS.md`` makes."""
    code, claims = _run(tmp_path, capsys, {"AGENTS.md": f"- See `{claim}`.\n", **files}, toml)
    return code, claims[claim]["status"], claims[claim]["why"]


def test_a_file_pyproject_declares_as_generated_is_unresolved_with_its_rule(tmp_path, capsys):
    # contract: ".gitignore paragraph": a path a build declares as an output is `unresolved` with the rule in the reason
    code, claims = _run(tmp_path, capsys, {"pyproject.toml": PYPROJECT, "pkg/__init__.py": "", "AGENTS.md": GUIDE})
    assert {k: (c["status"], c["generated"]) for k, c in claims.items() if k.startswith("pkg/_")} == {
        k: ("unresolved", v) for k, v in RULES.items()}
    assert claims["pkg/_version.py"]["why"] == f"pkg/ exists but pkg/_version.py does not; {RULES['pkg/_version.py']} generates it when the project is built"
    assert code == 0


def test_generated_ignore_settles_the_files_pyproject_declares_and_the_scan_exits_0(tmp_path, capsys):
    # contract: `generated = "ignore"` makes each such claim `unresolved_ignored`
    code, claims = _run(tmp_path, capsys, {"pyproject.toml": PYPROJECT, "pkg/__init__.py": "", "AGENTS.md": GUIDE}, 'generated = "ignore"\n')
    assert {k: c["status"] for k, c in claims.items() if k.startswith("pkg/_")} == dict.fromkeys(RULES, "unresolved_ignored")
    assert code == 0


def test_the_files_pyproject_declares_are_read_whatever_the_build_backend_is(tmp_path, capsys):
    # contract: the tables are read whatever `build-backend` names
    text = '[build-system]\nbuild-backend = "setuptools.build_meta"\n' + PYPROJECT
    assert _status(tmp_path, capsys, {"pyproject.toml": text}, "pkg/_version.py")[1] == "unresolved"


def test_setuptools_scm_write_to_is_declared_and_the_line_comes_from_the_text(tmp_path, capsys):
    text = '[tool.setuptools_scm]\n# the old key\nwrite_to = "pkg/_old.py"\n'
    assert _status(tmp_path, capsys, {"pyproject.toml": text}, "pkg/_old.py")[2].endswith(
        "pyproject.toml:3 (`[tool.setuptools_scm]` write_to) generates it when the project is built")


def test_a_path_in_the_tree_keeps_its_verdict_whatever_pyproject_declares(tmp_path, capsys):
    # contract: "A path in the source tree that the build does not write keeps its own status"
    assert _status(tmp_path, capsys, {"pyproject.toml": PYPROJECT, "pkg/_version.py": ""}, "pkg/_version.py")[1] == "ok"


def test_a_path_pyproject_does_not_declare_stays_a_failure_under_an_existing_directory(tmp_path, capsys):
    code, status, why = _status(tmp_path, capsys, {"pyproject.toml": PYPROJECT, "pkg/__init__.py": ""}, "pkg/other.py", 'generated = "ignore"\n')
    assert (code, status, why) == (1, "fail", "pkg/ exists but pkg/other.py does not")


@pytest.mark.parametrize("pyproject", [
    "[tool\nbroken",
    "tool = 3\n",
    "[tool]\nscikit-build = 3\nsetuptools_scm = [1]\n",
    "[tool.scikit-build]\ngenerate = 3\n",
    "[tool.scikit-build]\ngenerate = [3, 'pkg/_version.py', {path = 3}, {template = 'x'}]\n",
    "[tool.scikit-build]\ngenerate = [{path = 'pkg/_version.py'}, 3]\n",
    "[tool.scikit-build]\ngenerate = [3, {path = 'pkg/_version.py'}]\n",
    "[tool.setuptools_scm]\nversion_file = 3\nwrite_to = ['pkg/_version.py']\n",
    "[tool.hatch.build.hooks]\nvcs = 'pkg/_version.py'\n",
    "[tool.scikit-build.generate]\npath = 'pkg/_version.py'\n",
    "[[tool.setuptools_scm]]\nversion_file = 'pkg/_version.py'\n",
    "[[tool.hatch.build.hooks.vcs]]\nversion-file = 'pkg/_version.py'\n",
    "[tool.hatch.build.hooks.vcs]\nversion-file = ''\n",
    "[tool.setuptools_scm]\nversion_file = '/abs/_version.py'\n",
    "[tool.setuptools_scm]\nversion_file = '../_version.py'\n",
    "",
    "a = " + "[" * 5000 + "]" * 5000 + "\n",
    "n = " + "9" * 5000 + "\n",
])
def test_a_pyproject_of_the_wrong_shape_declares_nothing(tmp_path, capsys, pyproject):
    # contract: "A file ... nested too deep, or a table of the wrong shape, declares nothing"
    assert _status(tmp_path, capsys, {"pyproject.toml": pyproject, "pkg/__init__.py": ""}, "pkg/_version.py")[1:] == (
        "fail", "pkg/ exists but pkg/_version.py does not")
    assert generated._pyproject(pyproject) == []


def test_only_the_root_pyproject_is_read(tmp_path, capsys):
    files = {"sub/pyproject.toml": PYPROJECT, "sub/pkg/__init__.py": "", "pkg/__init__.py": ""}
    assert _status(tmp_path, capsys, files, "pkg/_version.py")[1] == "fail"


def test_a_declared_value_found_by_no_search_takes_the_line_of_the_header_or_line_1():
    inline = '[tool.setuptools_scm]\nversion_file = """pkg/_v.py"""\n'
    assert [(o.path, o.line) for o in generated._pyproject(inline)] == [("pkg/_v.py", 2)]
    assert [(o.path, o.line) for o in generated._pyproject("tool = {setuptools_scm = {version_file = 'pkg/_v.py'}}\n")] == [("pkg/_v.py", 1)]
    other_key = '[tool.setuptools_scm]\nfallback = "pkg/_v.py"\nversion_file = "pkg/_v.py"\n'
    assert [(o.path, o.line) for o in generated._pyproject(other_key)] == [("pkg/_v.py", 3)]
    before_header = 'version_file = "pkg/_v.py"\n[tool.setuptools_scm]\nversion_file = "pkg/_v.py"\n'
    assert [(o.path, o.line) for o in generated._pyproject(before_header)] == [("pkg/_v.py", 3)]
    escaped = "# c\n[tool.setuptools_scm]\nversion_file = \"pkg/\\u005fv.py\"\n"
    assert [(o.path, o.line) for o in generated._pyproject(escaped)] == [("pkg/_v.py", 2)]


CMAKE_EXE = "cmake_minimum_required(VERSION 3.20)\nproject(toy CXX)\nadd_executable(toy_tests tests/main.cpp)\n"
EXE_RULE = "CMakeLists.txt:3 (`add_executable` `toy_tests`)"


def test_a_cmake_executable_is_declared_and_generated_ignore_settles_it(tmp_path, capsys):
    # contract: ".gitignore paragraph": the executable of `add_executable(<name> ...)` is an output, as `<name>` and `<name>.exe`
    files = {"CMakeLists.txt": CMAKE_EXE, "tests/main.cpp": ""}
    assert _status(tmp_path, capsys, files, "./toy_tests") == (
        0, "unresolved", f"tried toy_tests; {EXE_RULE} generates it when the project is built")
    assert _status(tmp_path / "b", capsys, files, "./toy_tests.exe")[1] == "unresolved"
    code, status, why = _status(tmp_path / "c", capsys, files, "./toy_tests", 'generated = "ignore"\n')
    assert (code, status) == (0, "unresolved_ignored") and EXE_RULE in why


def test_an_executable_is_matched_by_its_path_relative_to_the_build_directory(tmp_path, capsys):
    files = {"tests/CMakeLists.txt": "add_executable(toy_tests main.cpp)\n", "tests/main.cpp": ""}
    assert _status(tmp_path, capsys, files, "tests/toy_tests")[1] == "unresolved"
    assert _status(tmp_path / "b", capsys, files, "tests/other_tests")[1] == "fail"


@pytest.mark.parametrize("cmake", [
    "add_executable(x IMPORTED)\n",
    "add_executable(x IMPORTED GLOBAL)\n",
    "add_executable(a ALIAS b)\n",
    "add_library(y STATIC y.c)\n",
    "add_executable(${NAME} main.c)\n",
    "add_executable($<TARGET_FILE:x>)\n",
    "add_executable()\n",
    "# add_executable(x main.c)\n",
    "message(STATUS add_executable(x main.c))\n",
    "",
])
def test_a_cmake_target_that_builds_no_executable_declares_nothing(tmp_path, capsys, cmake):
    assert generated._cmake("CMakeLists.txt", cmake, None) == []
    assert _status(tmp_path, capsys, {"CMakeLists.txt": cmake}, "./x", 'generated = "ignore"\n')[1] == "unresolved"


@pytest.mark.parametrize("cmake", [
    "add_executable(toy_tests MACOSX_BUNDLE main.c)\n",
    "add_executable(toy_tests WIN32 MACOSX_BUNDLE EXCLUDE_FROM_ALL main.c)\n",
])
def test_a_macosx_bundle_executable_is_not_declared_at_an_ordinary_path(tmp_path, capsys, cmake):
    assert generated._cmake("sub/CMakeLists.txt", cmake, None) == []
    files = {"sub/CMakeLists.txt": cmake, "sub/main.c": ""}
    assert _status(tmp_path, capsys, files, "sub/toy_tests", 'generated = "ignore"\n')[:2] == (1, "fail")


def test_an_add_executable_that_never_closes_is_read_to_the_end_of_the_file(tmp_path, capsys):
    assert [o.name for o in generated._cmake("CMakeLists.txt", "add_executable(x main.c\n", None)] == ["x", "x.exe"]
    assert [o.name for o in generated._cmake("CMakeLists.txt", "add_executable(", None)] == []
    assert _status(tmp_path, capsys, {"CMakeLists.txt": "add_executable(x main.c\n"}, "./x", 'generated = "ignore"\n')[1] == "unresolved_ignored"


MESON_EXE = "project('toy', 'cpp')\nexecutable('toy_tests', 'tests/main.cpp')\n"


def test_a_meson_executable_is_declared_and_generated_ignore_settles_it(tmp_path, capsys):
    # contract: ".gitignore paragraph": the executable of `executable('<name>', ...)` is an output, as `<name>` and `<name>.exe`
    files = {"meson.build": MESON_EXE, "tests/main.cpp": ""}
    rule = "meson.build:2 (`executable` `toy_tests`)"
    assert _status(tmp_path, capsys, files, "./toy_tests")[1:] == ("unresolved", f"tried toy_tests; {rule} generates it when the project is built")
    assert [(o.name, o.target) for o in generated._meson("meson.build", MESON_EXE)] == [("toy_tests", "toy_tests"), ("toy_tests.exe", "toy_tests")]
    assert _status(tmp_path / "c", capsys, files, "./toy_tests", 'generated = "ignore"\n')[:2] == (0, "unresolved_ignored")


GENERATOR = "gen = generator(prog, output: '@BASENAME@', arguments: ['@INPUT@', '@OUTPUT@'])\nsrcs = gen.process('src/loops.c.src')\n"


def test_a_generator_output_is_expanded_for_each_literal_process_argument(tmp_path, capsys):
    # contract: ".gitignore paragraph": `generator()` output with `@BASENAME@`, for each literal `.process()` argument
    files = {"meson.build": GENERATOR, "src/loops.c.src": ""}
    rule = "meson.build:1 (`generator` `gen`)"
    assert _status(tmp_path, capsys, files, "loops.c")[1:] == ("unresolved", f"tried loops.c; {rule} generates it when the project is built")
    assert _status(tmp_path / "b", capsys, files, "loops.c", 'generated = "ignore"\n')[:2] == (0, "unresolved_ignored")
    assert _status(tmp_path / "c", capsys, files, "src/loops.c")[1] == "fail"


def test_a_generator_template_and_each_process_argument_give_one_output_each():
    meson = ("g = generator(p, output: ['@BASENAME@.h', '@PLAINNAME@.out', 'fixed.txt'])\n"
             "a = g.process('src/a.in.tpl', ['src/b.tpl'], preserve_path_from: meson.current_source_dir())\nb = g.process('c.tpl')\n")
    assert sorted({o.path for o in generated._meson("sub/meson.build", meson)}) == sorted({
        "sub/src/a.in.h", "sub/src/a.in.tpl.out", "sub/src/b.h", "sub/src/b.tpl.out", "sub/src/fixed.txt",
        "sub/c.h", "sub/c.tpl.out", "sub/fixed.txt"})


def test_a_generator_without_preserve_path_from_flattens_the_source_directory():
    meson = "g = generator(p, output: '@BASENAME@.h')\ng.process('src/a.in.tpl')\n"
    assert [o.path for o in generated._meson("sub/meson.build", meson)] == ["sub/a.in.h"]


@pytest.mark.parametrize("root", ["meson.project_source_root()", "meson.current_build_dir()", "'src'", "root", "meson", ""])
def test_a_process_call_with_another_preserve_path_from_root_declares_nothing(root):
    meson = f"g = generator(p, output: '@BASENAME@.h')\ng.process('src/a.tpl', preserve_path_from: {root})\ng.process('b.tpl')\n"
    assert [o.path for o in generated._meson("meson.build", meson)] == ["b.h"]


def test_a_process_call_belongs_to_the_generator_assigned_before_it():
    meson = ("g = generator(p, output: '@BASENAME@.h')\na = g.process('a.in')\n"
             "g = generator(p, output: '@BASENAME@.c')\nb = g.process('b.in')\n")
    assert [(o.path, o.target) for o in generated._meson("meson.build", meson)] == [("a.h", "g"), ("b.c", "g")]
    assert [o.path for o in generated._meson("meson.build", "g = generator(p, output: '@BASENAME@.h')\ng = 1\ng.process('a.in')\n")] == []
    assert [o.path for o in generated._meson("meson.build", "g = generator(p, output: '@BASENAME@.h')\nif g == 1\ng.process('a.in')\nendif\n")] == ["a.h"]


@pytest.mark.parametrize("meson", [
    "g = generator(p, output: '@BASENAME@')\ng.process(files)\n",
    "g = generator(p, output: '@BASENAME@')\ng.process(srcs + ['a.c.src'])\n",
    "g = generator(p, output: '@BASENAME@')\ng.process(get_src('a.c.src'))\n",
    "g = generator(p, output: '@BASENAME@')\ng.process(['a.c.src'] + more)\n",
    "g = generator(p, output: '@BASENAME@')\nh.process('a.c.src')\n",
    "g = generator(p, output: '@BASENAME@')\nx.g.process('a.c.src')\n",
    "g = generator(p, output: '@BASENAME@')\nf(g, process('a.c.src'))\n",
    "g = generator(p, output: '@BASENAME@')\ng.other('a.c.src')\n",
    "g = generator(p, output: '@BASENAME@')\ng.process['a.c.src']\n",
    "g = generator(p, output: '@BASENAME@')\n",
    "g = generator(p, output: '@BASENAME@_@INDEX@')\ng.process('a.c.src')\n",
    "g = generator(p, output: '@BASENAME@$x')\ng.process('a.c.src')\n",
    "g = generator(p, output: base + '.c')\ng.process('a.c.src')\n",
    "generator(p, output: '@BASENAME@')\n",
    "x.generator(p, output: '@BASENAME@')\ng.process('a.c.src')\n",
    "g = generator(p, output: '@BASENAME@')\ng.process(\n",
    "g = generator(p, output: '@BASENAME@')\ng.process('@PLAINNAME@')\n",
    "g = generator(\n",
    "# g = generator(p, output: '@BASENAME@')\ng.process('a.c.src')\n",
    "",
])
def test_a_generator_with_a_computed_input_or_name_declares_nothing(meson):
    assert generated._meson("meson.build", meson) == []


def test_a_process_call_that_comes_before_its_generator_is_not_read():
    assert generated._meson("meson.build", "g.process('a.c.src')\ng = generator(p, output: '@BASENAME@')\n") == []


TEMPLATE = {"include/cfg/config.h.in": "#define V @V@\n", "include/cfg/other.h": "", "meson.build": "project('t')\n"}
TEMPLATE_RULE = "include/cfg/config.h.in (`template`)"


def test_a_missing_path_whose_in_template_the_tree_tracks_is_unresolved_with_the_template(tmp_path, capsys):
    # contract: ".gitignore paragraph": a missing path whose `<path>.in` the tree tracks is `unresolved` with the template as its rule
    code, claims = _run(tmp_path, capsys, {"AGENTS.md": "- See `include/cfg/config.h`.\n", **TEMPLATE})
    claim = claims["include/cfg/config.h"]
    assert (code, claim["status"], claim["generated"]) == (0, "unresolved", TEMPLATE_RULE)
    assert claim["why"] == f"include/cfg/ exists but include/cfg/config.h does not; {TEMPLATE_RULE} generates it when the project is built"


def test_generated_ignore_settles_a_path_whose_in_template_the_tree_tracks(tmp_path, capsys):
    # contract: `generated = "ignore"` makes each such claim `unresolved_ignored`
    code, status, why = _status(tmp_path, capsys, TEMPLATE, "include/cfg/config.h", 'generated = "ignore"\n')
    assert (code, status) == (0, "unresolved_ignored") and why.startswith(f'ignored by .dokimi/scan.toml (`generated = "ignore"`): {TEMPLATE_RULE}')


def test_a_path_without_a_tracked_template_or_in_the_tree_keeps_its_verdict(tmp_path, capsys):
    # contract: "A path in the source tree that the build does not write keeps its own status"
    assert _status(tmp_path, capsys, TEMPLATE, "include/cfg/missing.h", 'generated = "ignore"\n')[:2] == (1, "fail")
    assert _status(tmp_path / "b", capsys, TEMPLATE, "include/cfg/other.h")[1] == "ok"
    assert _status(tmp_path / "c", capsys, {**TEMPLATE, "include/cfg/config.h": ""}, "include/cfg/config.h")[1] == "ok"
    assert _status(tmp_path / "d", capsys, TEMPLATE, "include/config.h")[1] == "fail"
    assert _status(tmp_path / "e", capsys, TEMPLATE, "include/cfg/config.hpp")[1] == "fail"


def test_a_declared_output_keeps_its_own_rule_and_is_not_doubled_with_the_template(tmp_path, capsys):
    meson = "configure_file(input: 'include/cfg/config.h.in', output: 'include/cfg/config.h', configuration: conf)\n"
    code, claims = _run(tmp_path, capsys, {"AGENTS.md": "- See `include/cfg/config.h`.\n", **TEMPLATE, "meson.build": meson})
    assert claims["include/cfg/config.h"]["generated"] == "meson.build:1 (`configure_file`)"
    assert claims["include/cfg/config.h"]["why"].count(GENERATES_IT) == 1


def test_another_path_under_a_directory_a_build_writes_into_stays_a_failure(tmp_path, capsys):
    # contract: "`src/other.h` stays `fail`, a rename reads as a rename"
    files = {"src/meson.build": "custom_target('g', output: 'gen.h', command: [p])\n", "src/a.c": ""}
    assert _status(tmp_path, capsys, files, "src/other.h", 'generated = "ignore"\n')[:2] == (1, "fail")
    assert _status(tmp_path / "b", capsys, files, "src/gen.h", 'generated = "ignore"\n')[:2] == (0, "unresolved_ignored")


def test_a_directory_claim_is_not_settled_by_a_template(tmp_path, capsys):
    assert _status(tmp_path, capsys, {**TEMPLATE, "include/cfg.in": ""}, "include/cfg/")[1] == "ok"


EXTENSION = "py = import('python').find_installation()\npy.extension_module('_impl', 'src/_impl.pyx', install: true)\n"


def test_a_meson_extension_module_declares_the_c_file_cython_writes_for_its_pyx_source(tmp_path, capsys):
    # contract: ".gitignore paragraph": a Meson `extension_module` with a literal `.pyx` source declares `<file name>.c`, as Meson's Cython step names it
    files = {"meson.build": EXTENSION, "src/_impl.pyx": ""}
    assert [(o.name, o.path, o.kind, o.target, o.line) for o in generated._meson("meson.build", EXTENSION)] == [
        ("_impl.pyx.c", "_impl.pyx.c", "extension_module", "_impl", 2)]
    assert [o.path for o in generated._meson("sub/meson.build", "extension_module('m', 'a/m.pyx')\n")] == ["sub/m.pyx.c"]
    assert _status(tmp_path, capsys, files, "_impl.pyx.c")[1:] == (
        "unresolved", f"tried _impl.pyx.c; meson.build:2 (`extension_module` `_impl`){GENERATES_IT}")
    assert _status(tmp_path / "b", capsys, files, "_impl.pyx.c", 'generated = "ignore"\n')[:2] == (0, "unresolved_ignored")
    assert _status(tmp_path / "c", capsys, files, "_impl.pyx.cpp")[1] == "unresolved"
    assert "extension_module" not in _status(tmp_path / "c", capsys, files, "_impl.pyx.cpp")[2]
    assert "extension_module" not in _status(tmp_path / "d", capsys, files, "_impl.c")[2]


@pytest.mark.parametrize("override", ["override_options: ['cython_language=cpp']", "override_options: 'cython_language=cpp'",
                                      "override_options: ['warning_level=3', 'cython_language=cpp']"])
def test_a_meson_extension_module_with_cython_language_cpp_declares_the_cpp_file_only(override):
    # contract: ".gitignore paragraph": with `override_options: ['cython_language=cpp']` Cython writes `<file name>.cpp`, not `.c`
    assert [o.name for o in generated._meson("meson.build", f"py.extension_module('m', 'm.pyx', {override})\n")] == ["m.pyx.cpp"]


@pytest.mark.parametrize("meson", [
    "py.extension_module('m', 'm.pyx', override_options: ['cython_language=c'])\n",
    "py.extension_module('m', 'm.pyx', override_options: [opt])\n",
    "py.extension_module('m', 'm.pyx', override_options: 'cython_language=cpp' + x)\n",
    "py.extension_module('m', 'm.pyx', cython_args: ['cython_language=cpp'])\n",
    "py.extension_module('m', 'm.pyx', override_options + ['cython_language=cpp'])\n",
])
def test_a_meson_extension_module_without_the_literal_cpp_option_declares_the_c_file(meson):
    assert [o.name for o in generated._meson("meson.build", meson)] == ["m.pyx.c"]


@pytest.mark.parametrize("meson", [
    "py.extension_module('m', src)\n",
    "py.extension_module('m', 'a/' + name + '.pyx')\n",
    "py.extension_module('m', 'a' + '.pyx')\n",
    "py.extension_module('m', files('m.pyx'))\n",
    "py.extension_module('m', ['m.pyx'] + extra)\n",
    "py.extension_module('m', [x, 'm.pyx'][0])\n",
    "py.extension_module('m', ['m.py', 'm.c', 'm.pxd', '.pyx'])\n",
    "py.extension_module('m', 'm.py')\n",
    "py.extension_module('m.pyx')\n",
    "py.extension_module('m.pyx', 'm.c')\n",
    "py.extension_module('m', include_directories: 'm.pyx')\n",
    "# py.extension_module('m', 'm.pyx')\n",
    "py.extension_module()\n",
])
def test_a_meson_extension_module_with_no_literal_pyx_source_declares_nothing(meson):
    # contract: ".gitignore paragraph": a computed source, a `.py` source and a non-literal list declare nothing
    assert generated._meson("meson.build", meson) == []


def test_a_meson_file_that_ends_on_a_function_name_declares_nothing():
    # contract: only a call is read; a name that is the last token of the file has no `(` after it
    assert generated._meson("meson.build", "executable") == []
    assert generated._meson("meson.build", "x = 1\nextension_module") == []


def test_a_meson_extension_module_with_a_bare_override_options_name_still_declares_its_c_file():
    # contract: only `override_options: <value>` is the option; the name alone, with no colon after it, is read as no option
    assert [o.name for o in generated._meson("meson.build", "py.extension_module('m', 'm.pyx', override_options)\n")] == ["m.pyx.c"]


def test_a_meson_extension_module_whose_name_is_not_one_string_declares_its_file_with_no_target_name():
    # contract: the target name is the first argument only when it is one literal string
    assert [(o.name, o.target) for o in generated._meson("meson.build", "py.extension_module('m' + x, 'm.pyx')\n")] == [("m.pyx.c", "")]
    assert [(o.name, o.target) for o in generated._meson("meson.build", "py.extension_module('m', 'm.pyx')\n")] == [("m.pyx.c", "m")]


def test_a_directory_the_gitignore_ignores_above_the_base_is_not_a_build_directory_below_it(tmp_path):
    # contract: the build directory is one below the base; an ignored directory that holds the base is no part of the path below it
    files = {"meson.build": "", ".gitignore": "gone/\n"}
    assert _below(tmp_path, files, "gone/sub", "gone/sub/gen.h") == ""
    assert _below(tmp_path / "b", files, "", "gone/gen.h") == "gen.h"


def test_an_unanchored_ignore_rule_inside_the_build_directory_does_not_make_it_a_longer_prefix(tmp_path, capsys):
    # contract: ".gitignore paragraph": the ignored directory is the build directory only when it is the first segment below the base
    gen = {"AGENTS.md": "- See `build/gen/x.h`.\n", ".gitignore": "gen/\n", "gen/meson.build": "custom_target('g', output: 'x.h', command: [p])\n", "a.c": ""}
    code, claims = _run(tmp_path, capsys, gen, 'generated = "ignore"\n')
    assert (code, claims["build/gen/x.h"]["generated"]) == (0, "gen/meson.build:1 (`custom_target` `g`)")
    root = {**gen, "meson.build": "custom_target('r', output: 'x.h', command: [p])\n", "gen/meson.build": ""}
    code, claims = _run(tmp_path / "r", capsys, root, 'generated = "ignore"\n')
    assert "generated" not in claims["build/gen/x.h"]
    assert _below(tmp_path / "b", {".gitignore": "gen/\n", "a.c": ""}, "", "build/gen/x.h") == "gen/x.h"
    assert _below(tmp_path / "c", {".gitignore": "gen/\n", "a.c": ""}, "", "gen/x.h") == "x.h"
    assert _below(tmp_path / "d", {".gitignore": "out/debug/\n", "a.c": ""}, "", "out/debug/x.h") == "debug/x.h"


def test_only_the_meson_functions_are_read_after_no_dot():
    # contract: a call on an object (`x.configure_file(...)`, `x.custom_target(...)`, `x.executable(...)`) is not the function
    meson = ("x.configure_file(output: 'a.h')\nx.custom_target('t', output: 'b.h')\nx.executable('e', 'e.c')\n"
             "x.generator(p, output: 'c.h')\nconfigure_file(output: 'd.h')\n")
    assert [o.name for o in generated._meson("meson.build", meson)] == ["d.h"]


def test_a_meson_function_name_not_followed_by_a_parenthesis_declares_nothing():
    # contract: only a call is read; a function name inside a list is not one, whatever string follows it
    assert generated._meson("meson.build", "names = [executable]\n'z', 'main.c'\n") == []


@pytest.mark.parametrize("meson", [
    "library('z', 'z.c')\n",
    "shared_library('z', 'z.c')\n",
    "static_library('z', 'z.c')\n",
    "executable(name, 'main.c')\n",
    "executable('a' + 'b', 'main.c')\n",
    "executable(['z'], 'main.c')\n",
    "x.executable('z', 'main.c')\n",
    "# executable('z', 'main.c')\n",
    "executable(\n",
    "executable()\n",
    "",
])
def test_a_meson_call_that_is_no_literal_executable_declares_nothing(tmp_path, capsys, meson):
    assert [o for o in generated._meson("meson.build", meson) if o.name.startswith(("z", "a", "main"))] == []
    assert _status(tmp_path, capsys, {"meson.build": meson}, "./z", 'generated = "ignore"\n')[1] == "unresolved"


def test_a_process_call_in_the_value_of_the_assignment_that_rebinds_its_variable_uses_the_old_generator(tmp_path, capsys):
    # contract: ".gitignore paragraph": a `.process()` call belongs to the generator the variable was assigned last before it
    meson = "g = generator(p, output: '@BASENAME@.h', arguments: ['@INPUT@', '@OUTPUT@'])\ng = g.process('src/a.in')\n"
    files = {"sub/meson.build": meson, "sub/src/a.in": ""}
    assert [(o.path, o.target) for o in generated._meson("sub/meson.build", meson)] == [("sub/a.h", "g")]
    assert _status(tmp_path, capsys, files, "sub/a.h", 'generated = "ignore"\n')[:2] == (0, "unresolved_ignored")


def test_the_value_of_an_assignment_is_read_with_the_old_binding_to_the_end_of_its_statement():
    spread = "g = generator(p, output: '@BASENAME@.h')\ng = g.process(\n  'a.in',\n  ['b.in'],\n)\nh = g.process('c.in')\n"
    assert [o.path for o in generated._meson("meson.build", spread)] == ["a.h", "b.h"]
    nested = "g = generator(p, output: '@BASENAME@.h')\ng = join(\n  g.process('a.in'),\n  g.process('b.in'),\n)\n"
    assert [o.path for o in generated._meson("meson.build", nested)] == ["a.h", "b.h"]
    ternary = "g = generator(p, output: '@BASENAME@.h')\nsrcs = cond ? g.process('a.in') : g.process('b.in')\ng.process('c.in')\n"
    assert [o.path for o in generated._meson("meson.build", ternary)] == ["a.h", "b.h", "c.h"]


def test_a_variable_holding_the_result_of_process_is_no_generator_for_the_next_call():
    meson = "g = generator(p, output: '@BASENAME@.h')\ng = g.process('a.in')\ng.process('b.in')\n"
    assert [o.path for o in generated._meson("meson.build", meson)] == ["a.h"]


@pytest.mark.parametrize("kwarg", ["name_suffix: 'bin'", "name_prefix: 'lib'", "name_suffix: []", "name_suffix: suffix", "name_prefix: ''"])
def test_a_meson_executable_with_a_name_prefix_or_suffix_declares_nothing(tmp_path, capsys, kwarg):
    # contract: ".gitignore paragraph": the executable of `executable('<name>', ...)` is `<name>` and `<name>.exe`, unless the call renames it
    meson = f"executable('toy_tests', 'main.c', {kwarg})\n"
    assert generated._meson("sub/meson.build", meson) == []
    files = {"sub/meson.build": meson, "sub/main.c": ""}
    assert _status(tmp_path, capsys, files, "sub/toy_tests", 'generated = "ignore"\n')[:2] == (1, "fail")


def test_a_meson_executable_keeps_its_name_when_only_another_call_or_keyword_renames():
    meson = "executable('a', 'main.c', install: true)\nexecutable('b', 'main.c', name_suffix: 'bin')\nexecutable('c', 'main.c', 'name_suffix')\n"
    assert sorted({o.target for o in generated._meson("meson.build", meson)}) == ["a", "c"]


@pytest.mark.parametrize("cmake", [
    "set_target_properties(toy_tests PROPERTIES OUTPUT_NAME toy)\n",
    "set_target_properties(toy_tests PROPERTIES FOLDER x SUFFIX .bin)\n",
    "set_target_properties(other toy_tests PROPERTIES PREFIX lib)\n",
    "set_target_properties(toy_tests PROPERTIES RUNTIME_OUTPUT_NAME toy)\n",
    "set_target_properties(toy_tests PROPERTIES DEBUG_POSTFIX d)\n",
    "set_target_properties(toy_tests PROPERTIES OUTPUT_NAME_DEBUG toyd)\n",
    "set_target_properties(toy_tests PROPERTIES RUNTIME_OUTPUT_NAME_DEBUG toyd)\n",
    "set_property(TARGET toy_tests PROPERTY OUTPUT_NAME toy)\n",
    "set_property(TARGET other toy_tests APPEND PROPERTY SUFFIX .bin)\n",
    "set_property(TARGET toy_tests APPEND_STRING PROPERTY SUFFIX .bin)\n",
    "set_target_properties(toy_tests PROPERTIES\n  OUTPUT_NAME \"toy\")\n",
    "set_target_properties(toy_tests;other PROPERTIES OUTPUT_NAME renamed)\n",
    "set_property(TARGET toy_tests;other PROPERTY SUFFIX .bin)\n",
    "set_target_properties(toy_tests PROPERTIES RUNTIME_OUTPUT_DIRECTORY \"${CMAKE_BINARY_DIR}/bin\")\n",
    "set_target_properties(toy_tests PROPERTIES RUNTIME_OUTPUT_DIRECTORY_DEBUG bin/debug)\n",
    "set_property(TARGET toy_tests PROPERTY RUNTIME_OUTPUT_DIRECTORY bin)\n",
    "set_target_properties(toy_tests PROPERTIES MACOSX_BUNDLE TRUE)\n",
    "set_property(TARGET toy_tests PROPERTY MACOSX_BUNDLE ON)\n",
])
def test_a_cmake_executable_with_another_file_name_declares_nothing(tmp_path, capsys, cmake):
    # contract: ".gitignore paragraph": the executable of `add_executable(<name> ...)` is `<name>` and `<name>.exe`, unless its file name is set
    text = CMAKE_EXE + cmake
    assert generated._cmake("sub/CMakeLists.txt", text, None) == []
    files = {"sub/CMakeLists.txt": text, "sub/main.c": ""}
    assert _status(tmp_path, capsys, files, "sub/toy_tests", 'generated = "ignore"\n')[:2] == (1, "fail")


@pytest.mark.parametrize("setting", [
    'set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")\n',
    "set(CMAKE_RUNTIME_OUTPUT_DIRECTORY_DEBUG bin/debug)\n",
    'set(CMAKE_EXECUTABLE_SUFFIX ".elf")\n',
    "set(CMAKE_EXECUTABLE_SUFFIX_C .elf)\n",
])
def test_a_cmake_executable_is_not_declared_when_the_tree_sets_the_runtime_output_directory(tmp_path, capsys, setting):
    # contract: ".gitignore paragraph": the executable of `add_executable(<name> ...)` is `<name>` and `<name>.exe`, unless the build directory is set
    top = f"cmake_minimum_required(VERSION 3.20)\n{setting}add_subdirectory(sub)\n"
    files = {"CMakeLists.txt": top, "sub/CMakeLists.txt": "add_executable(toy_tests main.c)\n", "sub/main.c": ""}
    assert _status(tmp_path, capsys, files, "sub/toy_tests", 'generated = "ignore"\n')[:2] == (1, "fail")
    own = {"sub/CMakeLists.txt": setting + "add_executable(toy_tests main.c)\n", "sub/main.c": ""}
    assert _status(tmp_path / "own", capsys, own, "sub/toy_tests", 'generated = "ignore"\n')[:2] == (1, "fail")


@pytest.mark.parametrize("own", [
    'set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")\nadd_executable(toy_tests main.c)\n',
    'add_executable(toy_tests main.c)\nset(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")\n',
])
def test_a_cmake_executable_is_not_declared_whatever_the_order_or_directory_of_the_runtime_directory_set(tmp_path, capsys, own):
    # contract: ".gitignore paragraph": any `set(CMAKE_RUNTIME_OUTPUT_DIRECTORY ...)` of the tree, before or after the target, above, below or beside it, leaves the executables out
    sub = {"sub/CMakeLists.txt": own, "sub/main.c": ""}
    assert _status(tmp_path, capsys, sub, "sub/toy_tests", 'generated = "ignore"\n')[:2] == (1, "fail")
    sibling = {"a/CMakeLists.txt": own, "a/main.c": "", "b/CMakeLists.txt": "add_executable(toy_tests main.c)\n", "b/main.c": ""}
    assert _status(tmp_path / "s", capsys, sibling, "b/toy_tests", 'generated = "ignore"\n')[:2] == (1, "fail")
    deeper = {"sub/CMakeLists.txt": own, "sub/main.c": "", "sub/inner/CMakeLists.txt": "add_executable(toy_tests main.c)\n", "sub/inner/main.c": ""}
    assert _status(tmp_path / "d", capsys, deeper, "sub/inner/toy_tests", 'generated = "ignore"\n')[:2] == (1, "fail")


def test_a_cmake_executable_is_declared_when_only_a_comment_or_another_variable_names_the_runtime_directory(tmp_path, capsys):
    cmake = "# set(CMAKE_RUNTIME_OUTPUT_DIRECTORY bin)\nset(CMAKE_LIBRARY_OUTPUT_DIRECTORY lib)\nmessage(CMAKE_RUNTIME_OUTPUT_DIRECTORY)\n" \
        "unset(CMAKE_RUNTIME_OUTPUT_DIRECTORY bin)\n" + CMAKE_EXE
    files = {"CMakeLists.txt": cmake, "tests/main.cpp": ""}
    assert _status(tmp_path, capsys, files, "./toy_tests", 'generated = "ignore"\n')[:2] == (0, "unresolved_ignored")


@pytest.mark.parametrize("setting", [
    "set(CMAKE_RUNTIME_OUTPUT_DIRECTORYBackup OFF)\n",
    "set(CMAKE_RUNTIME_OUTPUT_DIRECTORY)\n",
    "set(CMAKE_RUNTIME_OUTPUT_DIRECTORY_DEBUG)\n",
    'set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "")\n',
    "set(CMAKE_EXECUTABLE_SUFFIXES .elf)\n",
    "set(CMAKE_EXECUTABLE_SUFFIX)\n",
    'set(CMAKE_EXECUTABLE_SUFFIX "")\n',
])
def test_a_cmake_executable_is_declared_when_the_runtime_directory_is_unset_or_another_variable(tmp_path, capsys, setting):
    # contract: ".gitignore paragraph": the executable of `add_executable(<name> ...)` is `<name>` and `<name>.exe`, unless the build directory is set
    files = {"sub/CMakeLists.txt": setting + "add_executable(toy_tests main.c)\n", "sub/main.c": ""}
    assert _status(tmp_path, capsys, files, "sub/toy_tests", 'generated = "ignore"\n')[:2] == (0, "unresolved_ignored")


def test_only_the_targets_a_property_renames_are_listed_as_renamed():
    cmake = ("set_property(TARGET a b APPEND PROPERTY SUFFIX .x)\nset_property(TARGET c APPEND_STRING PROPERTY PREFIX p)\n"
             "set_target_properties(d e PROPERTIES OUTPUT_NAME n)\nset_target_properties(f PROPERTIES FOLDER x)\n")
    assert generated._renamed(generated._cmake_commands(cmake)) == {"a", "b", "c", "d", "e"}


def test_the_last_target_before_properties_is_not_read_as_a_property_name():
    assert generated._renamed(generated._cmake_commands("set_target_properties(PREFIX PROPERTIES FOLDER x)\n")) == set()


@pytest.mark.parametrize("cmake", [
    "set_target_properties(toy_tests PROPERTIES FOLDER tests)\n",
    "set_target_properties(other PROPERTIES OUTPUT_NAME toy)\n",
    "set_property(TARGET other PROPERTY SUFFIX .bin)\n",
    "set_property(TARGET toy_tests PROPERTY FOLDER tests)\n",
    "set_property(GLOBAL PROPERTY SUFFIX toy_tests)\n",
    "set_property(DIRECTORY PROPERTY OUTPUT_NAME toy_tests)\n",
    "set_target_properties(toy_tests OUTPUT_NAME toy)\n",
    "set_target_properties(PROPERTIES OUTPUT_NAME)\n",
    "set_property(TARGET toy_tests)\n",
    "set_property(TARGET toy_tests PROPERTY)\n",
    "set_target_properties(toy_tests PROPERTIES FOLDER OUTPUT_NAME)\n",
    "set_tests_properties(toy_tests PROPERTIES OUTPUT_NAME toy)\n",
    "set_source_files_properties(toy_tests PROPERTIES SUFFIX .bin)\n",
    "set_property(TEST toy_tests PROPERTY OUTPUT_NAME toy)\n",
    "set_property(SOURCE toy_tests PROPERTY SUFFIX .bin)\n",
    "set_target_properties(\"toy_tests;other\" PROPERTIES OUTPUT_NAME renamed)\n",
    "set_target_properties(toy_tests\\;other PROPERTIES OUTPUT_NAME renamed)\n",
    "set_target_properties(toy_tests PROPERTIES ARCHIVE_OUTPUT_DIRECTORY lib)\n",
])
def test_a_cmake_executable_keeps_its_name_when_the_properties_leave_its_file_name(cmake):
    assert [o.name for o in generated._cmake("CMakeLists.txt", CMAKE_EXE + cmake, None)] == ["toy_tests", "toy_tests.exe"]


def test_an_unquoted_cmake_argument_is_a_list_and_a_quoted_or_bracket_one_is_not():
    cmake = 'f(a;b;;c d\\;e "f;g" [[h;i]] ;)\n'
    assert generated._cmake_commands(cmake) == [("f", [("a", 1), ("b", 1), ("c", 1), ("d\\;e", 1), ("f;g", 1), ("h;i", 1)])]


def test_a_semicolon_between_balanced_square_brackets_stays_in_one_cmake_argument():
    def args(text):
        return [a for a, _ in generated._cmake_commands(text)[0][1]]
    assert args("f(a[;b;]c d;e[x[;y]];z)\n") == ["a[;b;]c", "d", "e[x[;y]]", "z"]
    assert args("f(a[;b;c d]e;f)\n") == ["a[", "b", "c", "d]e", "f"]
    assert args("f(a];b[c;d)\n") == ["a]", "b[c", "d"]


def test_a_configure_file_with_a_bracketed_semicolon_in_its_input_declares_only_its_output(tmp_path, capsys):
    cmake = "configure_file(input[;out/stale.h;]template real.h)\n"
    files = {"CMakeLists.txt": cmake, "input[;out/stale.h;]template": "", "out/keep.h": ""}
    assert [o.name for o in generated._cmake("CMakeLists.txt", cmake, None)] == ["real.h"]
    assert _status(tmp_path, capsys, files, "out/stale.h", 'generated = "ignore"\n') == (1, "fail", "out/ exists but out/stale.h does not")


@pytest.mark.parametrize("empty", ['""', "[[]]", "[=[]=]"])
def test_an_empty_quoted_cmake_value_keeps_the_property_pairs_in_place(tmp_path, capsys, empty):
    commands = generated._cmake_commands(f"f(a {empty} b)\n")
    assert [a for a, _ in commands[0][1]] == ["a", "", "b"]
    text = CMAKE_EXE + f"set_target_properties(toy_tests PROPERTIES FOLDER {empty} OUTPUT_NAME renamed)\n"
    assert generated._cmake("sub/CMakeLists.txt", text, None) == []
    files = {"sub/CMakeLists.txt": text, "sub/main.c": ""}
    assert _status(tmp_path, capsys, files, "sub/toy_tests", 'generated = "ignore"\n')[:2] == (1, "fail")


def test_a_continued_meson_line_does_not_end_the_statement_or_move_a_line_number():
    meson = "g = \\\n  generator(p, output: '@BASENAME@.h')\nx = a + \\\n  g.process('a.in')\ng.process(\\\n 'b.in')\ng = 1\n"
    assert [(o.path, o.line) for o in generated._meson("meson.build", meson)] == [("a.h", 2), ("b.h", 2)]
    kept = "g = generator(p, output: '@BASENAME@.h')\ng = g.process('a.in') + \\\n  g.process('b.in')\ng.process('c.in')\n"
    assert [o.path for o in generated._meson("meson.build", kept)] == ["a.h", "b.h"]
    crlf = "g = \\\r\n generator(p, output: '@BASENAME@.h')\r\ng.process('a.in')\r\n"
    assert [o.path for o in generated._meson("meson.build", crlf)] == ["a.h"]


def test_a_generator_assigned_across_a_continued_line_settles_its_output(tmp_path, capsys):
    meson = "g = \\\n  generator(p, output: '@BASENAME@.h')\ng.process('a.in')\n"
    files = {"sub/meson.build": meson, "sub/a.in": ""}
    assert _status(tmp_path, capsys, files, "sub/a.h", 'generated = "ignore"\n')[:2] == (0, "unresolved_ignored")


GEN_H = {"meson.build": "custom_target('g', output: 'gen.h', command: [p])\n", "src/a.c": ""}
GEN_H_RULE = "meson.build:1 (`custom_target` `g`)"


@pytest.mark.parametrize("gitignore", [None, "build/\n", "/build\n"])
def test_a_path_through_the_build_directory_gets_the_rule_of_the_output_it_names(tmp_path, capsys, gitignore):
    # contract: ".gitignore paragraph": a path equal to a declared output's path below a leading build directory is `unresolved` with the rule, and `generated = "ignore"` settles it
    files = {**GEN_H, **({".gitignore": gitignore} if gitignore else {})}
    code, status, why = _status(tmp_path, capsys, files, "build/gen.h")
    assert (code, status) == (0, "unresolved")
    assert why.endswith(f"; {GEN_H_RULE}{GENERATES_IT}")
    assert _status(tmp_path / "b", capsys, files, "build/gen.h", 'generated = "ignore"\n')[:2] == (0, "unresolved_ignored")
    assert _status(tmp_path / "c", capsys, files, "gen.h", 'generated = "ignore"\n')[:2] == (0, "unresolved_ignored")


@pytest.mark.parametrize("gitignore", [None, "build/\n"])
def test_a_nested_output_named_through_the_build_directory_gets_the_rule_of_its_target(tmp_path, capsys, gitignore):
    files = {"tests/CMakeLists.txt": "add_executable(toy_tests main.cpp)\n", "tests/main.cpp": "", **({".gitignore": gitignore} if gitignore else {})}
    rule = "tests/CMakeLists.txt:1 (`add_executable` `toy_tests`)"
    code, claims = _run(tmp_path, capsys, {"AGENTS.md": "- Run `build/tests/toy_tests`.\n", **files})
    claim = claims["build/tests/toy_tests"]
    assert (code, claim["status"], claim["generated"]) == (0, "unresolved", rule)
    assert ("gitignore" in claim) == bool(gitignore)
    assert claim["why"].endswith(f"; {rule}{GENERATES_IT}")
    assert _status(tmp_path / "b", capsys, files, "build/tests/toy_tests", 'generated = "ignore"\n')[:2] == (0, "unresolved_ignored")


@pytest.mark.parametrize(("gitignore", "claim"), [
    ("dist/\n", "dist/gen.h"),
    ("gen.h\n", "out/gen.h"),
    ("# build/\n", "build/gen.h"),
])
def test_a_leading_directory_the_gitignore_ignores_or_a_build_directory_name_is_taken_off(tmp_path, capsys, gitignore, claim):
    status = _status(tmp_path, capsys, {**GEN_H, ".gitignore": gitignore}, claim, 'generated = "ignore"\n')
    assert status[:2] == (0, "unresolved_ignored")
    assert GEN_H_RULE in status[2]


@pytest.mark.parametrize("name", ["build", "_build", "builddir", "out"])
def test_each_build_directory_name_is_taken_off_without_a_gitignore(tmp_path, capsys, name):
    assert _status(tmp_path, capsys, GEN_H, f"{name}/gen.h", 'generated = "ignore"\n')[:2] == (0, "unresolved_ignored")


@pytest.mark.parametrize("claim", ["dist/gen.h", "buildx/gen.h", "x/build/gen.h", "build.d/gen.h"])
def test_a_leading_directory_that_is_neither_ignored_nor_a_build_directory_name_is_kept(tmp_path, capsys, claim):
    code, status, why = _status(tmp_path, capsys, GEN_H, claim, 'generated = "ignore"\n')
    assert (code, status, why) == (0, "unresolved", f"tried {claim}")


def test_a_path_that_is_only_the_build_directory_is_not_taken_off_to_an_empty_path(tmp_path, capsys):
    # an output of a `.cmake` module has no known path, so it sits under "", which an empty path would match
    files = {"cmake/m.cmake": "configure_file(a.h.in gen.h)\n", ".gitignore": "build/\n"}
    from dokimi.repos.l0.adapters import _build_names
    from dokimi.repos.l0.core import Scan
    from dokimi.repos.source import WorkTree

    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    scan = Scan(WorkTree(tmp_path), frozenset())
    assert generated.outputs(scan, _build_names)[1].keys() == {""}
    assert [generated.rule_for(scan, _build_names, [p], "") for p in ("build", "out", "build/gen.h")] == ["", "", ""]
    code, claims = _run(tmp_path / "b", capsys, {"AGENTS.md": "- See `build/` and `build/gen.h`.\n", **files})
    assert [("generated" in c) for k, c in claims.items() if k.startswith("build")] == [False, False]
    assert code == 0


def test_rule_for_reads_a_path_below_the_build_directory_from_the_root_of_a_scan_that_has_tried_no_path(tmp_path):
    from dokimi.repos.l0.adapters import _build_names
    from dokimi.repos.l0.core import Scan
    from dokimi.repos.source import WorkTree

    for rel, text in GEN_H.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    scan = Scan(WorkTree(tmp_path), frozenset())
    assert not hasattr(scan, "bases")
    assert generated.rule_for(scan, _build_names, ["build/gen.h"], "") == GEN_H_RULE


def _below(tmp_path, files: dict[str, str], base: str, path: str) -> str:
    from dokimi.repos.l0.core import Scan
    from dokimi.repos.source import WorkTree

    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    return generated._below_build_dir(Scan(WorkTree(tmp_path), frozenset()), base, path)


def test_a_path_outside_the_base_or_with_no_build_directory_has_nothing_left(tmp_path):
    # contract: the result is the path below the build directory, or "" (never None) when it has none
    assert _below(tmp_path, GEN_H, "sub", "other/build/gen.h") == ""
    assert _below(tmp_path / "b", GEN_H, "", "xgen.h") == ""
    assert _below(tmp_path / "c", GEN_H, "", "build/gen.h") == "gen.h"


def test_a_directory_below_the_base_that_the_tree_holds_is_no_build_directory(tmp_path):
    # contract: a leading directory the tree holds is a source directory, also when a nested base is in front of it
    files = {"sub/meson.build": "", "sub/dist/tool.sh": "", ".gitignore": "dist/\n"}
    assert _below(tmp_path, files, "sub", "sub/dist/gen.h") == ""
    assert _below(tmp_path / "b", {**files, ".gitignore": "gone/\n"}, "sub", "sub/gone/gen.h") == "sub/gen.h"


@pytest.mark.parametrize("gitignore", [None, "build/\n"])
def test_a_build_directory_name_the_tree_holds_is_a_source_directory_and_its_missing_file_fails(tmp_path, capsys, gitignore):
    # contract: "any other path under a directory the tree holds is a rename": a tracked `build/` is no build directory, ignored or not
    ignore = {".gitignore": gitignore} if gitignore else {}
    code, status, why = _status(tmp_path, capsys, {**GEN_H, "build/tool.sh": "", **ignore}, "build/gen.h", 'generated = "ignore"\n')
    assert GEN_H_RULE not in why
    assert (code, status) == ((0, "unresolved") if gitignore else (1, "fail"))


def test_a_path_through_the_build_directory_that_no_output_declares_stays_as_it_was(tmp_path, capsys):
    code, status, why = _status(tmp_path, capsys, {**GEN_H, ".gitignore": "build/\n"}, "build/other.h", 'generated = "ignore"\n')
    assert (code, status) == (0, "unresolved")
    assert GEN_H_RULE not in why


@pytest.mark.parametrize("gitignore", [None, "build/\n"])
def test_a_tracked_link_to_a_directory_named_build_is_a_source_directory_and_its_missing_file_fails(tmp_path, capsys, gitignore):
    # contract: "any other path under a directory the tree holds is a rename": a link to a directory is a directory the tree holds
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "tool.sh").write_text("", encoding="utf-8")
    (tmp_path / "build").symlink_to("tools", target_is_directory=True)
    ignore = {".gitignore": gitignore} if gitignore else {}
    code, status, why = _status(tmp_path, capsys, {**GEN_H, **ignore}, "build/gen.h", 'generated = "ignore"\n')
    assert GEN_H_RULE not in why
    assert (code, status) == ((0, "unresolved") if gitignore else (1, "fail"))


@pytest.mark.parametrize("gitignore", [None, "build/\n"])
def test_a_nested_guidance_path_through_the_build_directory_keeps_its_directory(tmp_path, capsys, gitignore):
    # contract: ".gitignore paragraph": the build directory below the directory a path is tried from is taken off, and what is left stays below that directory
    ignore = {".gitignore": gitignore} if gitignore else {}
    nested = {"sub/AGENTS.md": "- See `build/gen.h`.\n", "sub/meson.build": "custom_target('g', output: 'gen.h', command: [p])\n", "sub/a.c": "", **ignore}
    rule = "sub/meson.build:1 (`custom_target` `g`)"
    code, claims = _run(tmp_path, capsys, nested, 'generated = "ignore"\n')
    assert (code, claims["build/gen.h"]["status"], claims["build/gen.h"]["generated"]) == (0, "unresolved_ignored", rule)
    near = {**nested, "meson.build": "custom_target('r', output: 'gen.h', command: [p])\n"}
    assert _run(tmp_path / "n", capsys, near)[1]["build/gen.h"]["generated"] == rule
    root_claim = {"AGENTS.md": "- See `sub/build/gen.h`.\n", "sub/a.c": "", "meson.build": "custom_target('r', output: 'gen.h', command: [p])\n", **ignore}
    code, claims = _run(tmp_path / "r", capsys, root_claim, 'generated = "ignore"\n')
    assert (code, claims["sub/build/gen.h"]["status"], "generated" in claims["sub/build/gen.h"]) == (0, "unresolved", False)
