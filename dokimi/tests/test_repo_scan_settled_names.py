# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Names the tree or the running Python declares, which ``identifiers = "fail"`` does not fail (contract §8)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.repos.l0.config import apply_config, parse_config
from dokimi.repos.l0.core import is_doc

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
    # prose: a doc
    ("LICENSE.txt", True),
    ("NOTES.txt", True),
    ("README.txt", True),
    ("docs/system-requirements.md", True),
    ("docs/constraints.md", True),
    ("requirements/README.md", True),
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
