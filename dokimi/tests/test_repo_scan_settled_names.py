# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Names the tree or the running Python declares, which ``identifiers = "fail"`` does not fail (contract §8)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.repos.l0.config import apply_config, parse_config
from dokimi.repos.l0.doc_files import is_doc

FAIL = 'identifiers = "fail"\n'


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _scan(capsys, root: Path) -> tuple[int, dict[str, dict]]:
    """The exit code of ``repo scan --fail-on fail`` and its claims by text."""
    args = build_parser().parse_args(["repo", "scan", str(root), "--fail-on", "fail", "--json"])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, {c["claim"]: c for c in json.loads(capsys.readouterr().out)["data"]["claims"]}


@pytest.mark.parametrize("path, doc", [
    # build and dependency files with a doc suffix: their words are code
    ("CMakeLists.txt", False),
    ("src/CMakeLists.txt", False),
    ("meson_options.txt", False),
    ("sub/meson_options.txt", False),
    ("requirements.txt", False),
    ("requirements-dev.txt", False),
    ("dev-requirements.txt", False),
    ("ci/test-requirements.txt", False),
    ("constraints.txt", False),
    ("ci/constraints-py313.txt", False),
    ("requirements/base.txt", False),
    ("docs/requirements.rst", False),  # a name that starts with `requirements`, whatever its suffix, as before
    ("ci/Dev-Requirements.TXT", False),  # a name that ends with `requirements.txt`, in any case
    ("docs/system-requirements.txt", False),  # the name cannot tell prose from a pip file: read as code
    # prose: a doc
    ("docs/notes-requirements-summary.txt", True),  # `requirements` in the middle of a name is no pip file
    ("docs/Requirements-notes.txt", True),
    ("LICENSE.txt", True),
    ("NOTES.txt", True),
    ("README.txt", True),
    ("docs/system-requirements.md", True),
    ("docs/constraints.md", True),
    ("requirements/README.md", True),
    ("docs/guide.adoc", True),
])
def test_the_identifier_check_reads_build_and_dependency_files_as_code(path, doc):
    assert is_doc(path) is doc


def test_a_name_only_meson_options_txt_spells_is_found(tmp_path, capsys):
    code, claims = _scan(capsys, _write(tmp_path, {
        ".dokimi/scan.toml": FAIL,
        "meson.build": "project('toy', 'c')\nthreading = get_option('mkl_threading')\n",
        "meson_options.txt": "option('mkl_threading', type: 'combo', choices: ['intel_thread', 'sequential'], "
                             "value: 'intel_thread')\n",
        "AGENTS.md": "- `meson_options.txt` holds the options: `mkl_threading` picks the layer, `intel_thread` by default.\n",
    }))
    assert claims["intel_thread"]["status"] == "ok"
    assert code == 0


def _settled(files: list[str], *names: str) -> dict[str, tuple[str, str]]:
    """The status and reason ``apply_config`` gives each name, a bare identifier no tracked file has, under ``identifiers = "fail"``."""
    claims = [{"kind": "identifier", "claim": n, "status": "fail", "why": f"`{n}` not found in tracked non-doc files"}
              for n in names]
    apply_config(claims, parse_config(FAIL), files)
    return {c["claim"]: (c["status"], c["why"]) for c in claims}


def test_a_name_of_a_tracked_example_directory_is_ok_stem(tmp_path, capsys):
    code, claims = _scan(capsys, _write(tmp_path, {
        ".dokimi/scan.toml": FAIL,
        "examples/pybind11/onemkl_gemv/README.md": "# onemkl_gemv\n",
        "examples/pybind11/onemkl_gemv/main.cpp": "int main() { return 0; }\n",
        "examples/pybind11/use_kernel_bundle/CMakeLists.txt": "project(use_kernel_bundle CXX)\n",
        "AGENTS.md": "- The `onemkl_gemv` and `use_kernel_bundle` examples require Intel DPC++.\n",
    }))
    assert claims["onemkl_gemv"]["status"] == "ok_stem"
    assert claims["onemkl_gemv"]["why"] == "`onemkl_gemv` names the directory examples/pybind11/onemkl_gemv"
    assert claims["use_kernel_bundle"]["status"] == "ok"  # the word of its CMakeLists.txt is found first
    assert code == 0


def test_a_directory_name_is_any_level_of_the_tree_and_the_first_in_sorted_order():
    got = _settled(["examples/pybind11/only_docs/README.md", "b/shared/x.py", "a/shared/y.py"],
                   "only_docs", "pybind11", "examples", "shared")
    assert got["only_docs"] == ("ok_stem", "`only_docs` names the directory examples/pybind11/only_docs")
    assert got["pybind11"] == ("ok_stem", "`pybind11` names the directory examples/pybind11")
    assert got["examples"] == ("ok_stem", "`examples` names the directory examples")
    assert got["shared"] == ("ok_stem", "`shared` names the directory a/shared")


def test_a_file_stem_reads_before_a_directory_of_that_name():
    got = _settled(["tools/bench_x/run.py", "src/bench_x.py"], "bench_x")
    assert got["bench_x"] == ("ok_stem", "`bench_x` names src/bench_x.py (no extension)")


def test_an_ignore_entry_for_a_directory_name_matches_nothing_with_either_setting():
    for setting in ("", FAIL):
        claims = [{"kind": "identifier", "claim": "onemkl_gemv", "status": "fail", "why": "not found in tracked non-doc files"}]
        block = apply_config(claims, parse_config(setting + '[[ignore]]\npattern = "onemkl_*"\nreason = "examples"\n'),
                             ["examples/onemkl_gemv/main.cpp"])
        assert claims[0]["status"] == "ok_stem" and block["ignore"][0]["hits"] == 0


def test_a_qualified_or_dotted_name_or_a_file_name_is_no_directory_name():
    got = _settled(["examples/onemkl_gemv/main.cpp", "README.md"], "sycl::onemkl_gemv", "pkg.onemkl_gemv",
                   "onemkl_gemv.cpp", "README")
    assert {n: s for n, (s, _) in got.items()} == {"sycl::onemkl_gemv": "fail", "pkg.onemkl_gemv": "fail",
                                                   "onemkl_gemv.cpp": "fail", "README": "fail"}


def test_a_qualified_name_is_not_settled_by_a_directory_or_file_of_that_exact_name():
    got = _settled(["examples/sycl::onemkl_gemv/README.md", "src/sycl::other.cpp"], "sycl::onemkl_gemv", "sycl::other")
    assert {n: s for n, (s, _) in got.items()} == {"sycl::onemkl_gemv": "fail", "sycl::other": "fail"}


HEADERS = {
    "Python.h": '#include "dictobject.h"\n',
    "dictobject.h": "PyAPI_FUNC(int) PyDict_GetItemRef(PyObject *mp, PyObject *key, PyObject **result);\n"
                    "PyAPI_FUNC(PyObject *) PyDict_GetItem(PyObject *mp, PyObject *key);\n",
    "modsupport.h": "PyAPI_FUNC(int) PyModule_AddObjectRef(PyObject *mod, const char *name, PyObject *value);\n",
    "cpython/object.h": "#define PyBUF_WRITABLE 0x0001\nstatic inline void Py_INCREF(PyObject *op) {}\n#define Py_DECREF(op) Py_DecRef(op)\n"
                        "#define PY_SSIZE_T_CLEAN\ntypedef Py_ssize_t Py_hash_t;\n/* a Python and a PYTHON word */\n",
    "modsupport2.h": "PyAPI_FUNC(PyObject *) Py_BuildValue(const char *, ...);\n",
    "zz.h": "/* PyDict_GetItemRef again */\n",
    "README.txt": "PyNotes_InAReadme is no header\n",
}


def _include(tmp_path: Path, monkeypatch, files: dict[str, str] = HEADERS) -> Path:
    """A fake include directory in place of the running Python's, so no test reads the real headers."""
    import sysconfig

    include = _write(tmp_path / "include", files) if files else tmp_path / "include"
    real = sysconfig.get_path
    monkeypatch.setattr(sysconfig, "get_path", lambda name, *a, **kw: str(include) if name == "include" else real(name, *a, **kw))
    return include


def _block(files: list[str], *names: str) -> tuple[dict[str, tuple[str, str]], list[str]]:
    claims = [{"kind": "identifier", "claim": n, "status": "fail", "why": f"`{n}` not found in tracked non-doc files"}
              for n in names]
    block = apply_config(claims, parse_config(FAIL), files)
    return {c["claim"]: (c["status"], c["why"]) for c in claims}, block["warnings"]


def test_a_c_api_name_the_cpython_headers_declare_is_ok_builtin(tmp_path, monkeypatch):
    _include(tmp_path, monkeypatch)
    got, warnings = _block([], "PyDict_GetItemRef", "PyBUF_WRITABLE", "PyDict_GetItemRaf", "PyArray_Resize")
    assert got["PyDict_GetItemRef"] == ("ok_builtin", "`PyDict_GetItemRef` is declared by the CPython headers (dictobject.h)")
    assert got["PyBUF_WRITABLE"] == ("ok_builtin", "`PyBUF_WRITABLE` is declared by the CPython headers (cpython/object.h)")
    assert got["PyDict_GetItemRaf"][0] == got["PyArray_Resize"][0] == "fail"  # a misspelt name, and NumPy's C API
    assert warnings == []


def test_a_py_underscore_or_py_upper_name_the_headers_declare_is_ok_builtin(tmp_path, monkeypatch):
    _include(tmp_path, monkeypatch)
    got, _ = _block([], "Py_INCREF", "Py_BuildValue", "PY_SSIZE_T_CLEAN", "Py_ssize_t", "Py_DECREF", "Python", "PYTHON", "Py_",
                    "Py_Gone")
    assert got["Py_INCREF"] == ("ok_builtin", "`Py_INCREF` is declared by the CPython headers (cpython/object.h)")
    assert got["Py_BuildValue"][0] == got["PY_SSIZE_T_CLEAN"][0] == got["Py_ssize_t"][0] == got["Py_DECREF"][0] == "ok_builtin"
    assert got["Py_Gone"][0] == "fail"  # no header declares it
    assert got["Python"][0] == got["PYTHON"][0] == got["Py_"][0] == "fail"  # words of a comment, of no C API shape


def test_only_a_dot_h_file_of_the_include_directory_declares_a_name(tmp_path, monkeypatch):
    _include(tmp_path, monkeypatch)
    got, _ = _block([], "PyNotes_InAReadme")
    assert got["PyNotes_InAReadme"][0] == "fail"


def test_an_ignore_entry_for_a_c_api_name_the_headers_declare_matches_nothing_with_either_setting(tmp_path, monkeypatch):
    _include(tmp_path, monkeypatch)
    for setting in ("", FAIL):
        claims = [{"kind": "identifier", "claim": "PyBUF_WRITABLE", "status": "fail", "why": "not found in tracked non-doc files"}]
        block = apply_config(claims, parse_config(setting + '[[ignore]]\npattern = "PyBUF_*"\nreason = "CPython"\n'))
        assert claims[0]["status"] == "ok_builtin" and block["ignore"][0]["hits"] == 0


@pytest.mark.parametrize("files", [{}, {"dictobject.h": HEADERS["dictobject.h"]}], ids=["no-directory", "no-python-h"])
def test_without_python_h_a_c_api_name_keeps_its_verdict_and_the_scan_says_so_once(tmp_path, monkeypatch, files):
    include = _include(tmp_path, monkeypatch, files)
    got, warnings = _block([], "PyDict_GetItemRef", "PyDict_GetItem")
    assert got["PyDict_GetItemRef"][0] == got["PyDict_GetItem"][0] == "fail"
    assert warnings == [f"CPython headers not read: {include} has no Python.h, so a C API name keeps its verdict"]


@pytest.mark.parametrize("agents", ["`PyDict_{GetItem,SetItem}`\n", "`PyDict_{GetItem,SetItem}` `PyDict_GetItemRef`\n"],
                         ids=["a-brace", "a-brace-and-a-bare-name"])
def test_without_python_h_a_scan_with_a_brace_of_c_api_names_says_so_once(tmp_path, monkeypatch, capsys, agents):
    include = _include(tmp_path, monkeypatch, {"dictobject.h": HEADERS["dictobject.h"]})
    root = _write(tmp_path / "repo", {"AGENTS.md": agents})
    args = build_parser().parse_args(["repo", "scan", str(root), "--json"])
    args.func(args)
    data = json.loads(capsys.readouterr().out)["data"]
    said = [f"CPython headers not read: {include} has no Python.h, so a C API name keeps its verdict"]
    assert data["scan_config"]["warnings"] == said
    assert [w for w in data["warnings"] if "headers" in w] == said


def test_a_python_with_no_include_directory_keeps_the_verdict_and_says_so(monkeypatch):
    import sysconfig

    monkeypatch.setattr(sysconfig, "get_path", lambda name, *a, **kw: None)
    got, warnings = _block([], "PyDict_GetItemRef")
    assert got["PyDict_GetItemRef"][0] == "fail"
    assert warnings == ["CPython headers not read: the running Python names no include directory, "
                        "so a C API name keeps its verdict"]


def test_an_include_directory_the_walk_cannot_list_keeps_the_verdict_and_says_so(tmp_path, monkeypatch):
    import os

    include = _include(tmp_path, monkeypatch)
    real = os.walk

    def walk(top, *args, onerror=None, **kwargs):
        onerror(PermissionError(13, "Permission denied", str(include / "cpython")))
        yield from real(top, *args, **kwargs)

    monkeypatch.setattr(os, "walk", walk)
    got, warnings = _block([], "PyDict_GetItemRef")
    assert got["PyDict_GetItemRef"][0] == "fail"
    assert warnings == [f"CPython headers not read: {include / 'cpython'} under {include} cannot be read "
                        "(Permission denied), so a C API name keeps its verdict"]


def test_a_header_that_cannot_be_read_keeps_the_verdict_and_says_so(tmp_path, monkeypatch):
    include = _include(tmp_path, monkeypatch)
    (include / "gone.h").symlink_to(include / "nowhere.h")
    got, warnings = _block([], "PyDict_GetItemRef")
    assert got["PyDict_GetItemRef"][0] == "fail"
    assert len(warnings) == 1 and warnings[0].startswith(f"CPython headers not read: {include / 'gone.h'} under {include} ")


def test_no_header_is_read_for_a_claim_a_stem_a_directory_or_a_builtin_settles_or_of_another_shape(monkeypatch):
    import sysconfig

    def no_read(name, *a, **kw):
        raise AssertionError("the headers were read")

    monkeypatch.setattr(sysconfig, "get_path", no_read)
    got, warnings = _block(["src/PyWidget.c", "PyTools/x.c"], "PyWidget", "PyTools", "ImportError", "load_widget",
                           "pkg.PyDict_GetItemRef")
    assert [s for s, _ in got.values()] == ["ok_stem", "ok_stem", "ok_builtin", "fail", "fail"]
    assert warnings == []


def test_the_c_api_names_of_the_issue_settle_and_their_ignore_matches_nothing(tmp_path, monkeypatch, capsys):
    _include(tmp_path, monkeypatch)
    code, claims = _scan(capsys, _write(tmp_path / "repo", {
        ".dokimi/scan.toml": FAIL + '[[ignore]]\npattern = "PyArray_*"\nreason = "NumPy C API"\n',
        "pyproject.toml": '[project]\nname = "capi-repro"\nversion = "0"\ndependencies = ["numpy"]\n',
        "src/ext.c": "#include <Python.h>\nstatic PyObject *f(PyObject *self, PyObject *args) { return PyLong_FromLong(0); }\n",
        "AGENTS.md": "### Notes\n\n- The module init calls `PyModule_AddObjectRef`.\n"
                     "- Read a key with `PyDict_GetItemRef`, not `PyDict_GetItem`.\n"
                     "- A buffer is requested with `PyBUF_WRITABLE`.\n- `resize` wraps `PyArray_Resize`.\n"
                     "- Balance `Py_INCREF` with `Py_DECREF`.\n",
    }))
    assert {n: claims[n]["status"] for n in ("PyModule_AddObjectRef", "PyDict_GetItemRef", "PyDict_GetItem",
                                             "PyBUF_WRITABLE", "PyArray_Resize", "Py_INCREF")} == {
        "PyModule_AddObjectRef": "ok_builtin", "PyDict_GetItemRef": "ok_builtin", "PyDict_GetItem": "ok_builtin",
        "PyBUF_WRITABLE": "ok_builtin", "PyArray_Resize": "unresolved_ignored", "Py_INCREF": "ok_builtin"}
    assert claims["Py_DECREF"]["status"] == "ok_builtin"
    assert code == 0
