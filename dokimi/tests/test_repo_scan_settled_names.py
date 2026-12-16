# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Names the tree or the running Python declares, which ``identifiers = "fail"`` does not fail (contract §8)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.cli import build_parser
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
