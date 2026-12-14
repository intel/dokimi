# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1883: ``meson.build``, ``meson.options`` and a NumPy ``*.c.src`` template name read as paths in a code span."""

from __future__ import annotations

import pytest

from dokimi.repos import parse_manifest
from dokimi.repos.l0 import braces, scan_repo
from dokimi.repos.l0.core import ROOT_FILES
from dokimi.repos.source import WorkTree

_MANIFEST = {"schema": "repo_manifest.v1", "id": "case", "source": {"url": "https://github.com/acme/case"},
             "guidance": {"globs": ["**/AGENTS.md"]}, "entry_points": {"grade": "true"}, "tasks": "ev/tasks"}

_AGENTS = ("### Notes\n\n- Build flags live in `meson.build`, options in `meson.options`.\n"
           "- `Makefile` wraps the build.\n- Edit `loops.c.src`, not the C file it generates.\n")
_TREE = {"meson.build": "project('r', 'c')\n", "meson.options": "option('x', type: 'boolean')\n",
         "Makefile": "all:\n\ttrue\n", "src/loops.c.src": "int f(void);\n"}


def _path_claims(root, files):
    for rel, text in {"AGENTS.md": _AGENTS, **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    claims = scan_repo(WorkTree(root), parse_manifest({**_MANIFEST, "eval_dir": "ev"}))["claims"]
    return {c["claim"]: c["status"] for c in claims if c["kind"] == "path"}


@pytest.mark.parametrize("span", ["loops.c.src", "mkl_umath_loops.h.src", "x.py.src", "src/loops.c.src", "{a,b}.c.src",
                                  "{a.c.src,b.h.src}", "{a.h,b.c.src}", "{a.c.src,b.h}"])
def test_a_template_name_with_a_known_extension_before_src_is_a_path(span):
    assert braces.pathlike(span) is True


@pytest.mark.parametrize("span", ["foo.src", "numpy.src", "numpy.random", "github.head_ref", "a.build.src", "x.c.srcs",
                                  "{a.src,b.h}", "{a.c.src,b.src}"])
def test_a_bare_word_with_src_or_an_unknown_extension_is_no_path(span):
    assert braces.pathlike(span) is False


def test_the_meson_names_are_root_files():
    assert {"meson.build", "meson.options"} <= ROOT_FILES
    assert braces.pathlike("meson.build") is False  # no extension in the list: the root-file set carries it


def test_a_meson_file_and_a_template_the_guidance_names_are_claims_that_fail_once_deleted(tmp_path):
    assert _path_claims(tmp_path / "a", _TREE) == {
        "meson.build": "ok", "meson.options": "ok", "Makefile": "ok", "loops.c.src": "ok_basename"}
    assert _path_claims(tmp_path / "b", {"src/a.c": ""}) == {
        "meson.build": "unresolved", "meson.options": "unresolved", "Makefile": "unresolved", "loops.c.src": "unresolved"}
