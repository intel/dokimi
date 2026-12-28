# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Of several copies of a ``pytest --pyargs`` module, the claim names one at an import root, else the nearest to the guidance file
(docs/repo-evaluation-contract.md, section 8, the ``match`` sentence of "`--baseline FILE` reads an earlier report"; #2218)."""

from __future__ import annotations

import json

import pytest

from repo_eval_fixture import cli_parser

MANIFEST = "schema: repo_manifest.v1\nid: modules\nsource: {url: https://github.com/example/modules}\nguidance:\n  globs: ['**/AGENTS.md']\n"
COPIES = {"a/x/pkg/test_k.py": "def test_far(): pass\n", "b/y/pkg/test_k.py": "def test_near(): pass\n"}


def _scan(root, capsys, *argv: str) -> tuple[int, dict[str, dict]]:
    """The exit code of ``repo scan`` and its pytest claims by their text."""
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest", str(root / ".github/dokimi/repo.yaml"), *argv, "--json"])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, {c["claim"]: c for c in json.loads(capsys.readouterr().out)["data"]["claims"] if c["kind"].startswith("pytest_")}


def _tree(root, guide: str, words: str, files: dict[str, str]):
    for rel, text in {".github/dokimi/repo.yaml": MANIFEST, "pyproject.toml": "[tool.pytest.ini_options]\n",
                      guide: f"```bash\npytest --pyargs {words}\n```\n", **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def test_the_copy_nearest_the_guidance_file_is_named_and_a_node_is_read_in_it(tmp_path, capsys):
    claims = _scan(_tree(tmp_path, "b/AGENTS.md", "pkg.test_k::test_near", COPIES), capsys)[1]
    assert (claims["pkg.test_k"]["status"], claims["pkg.test_k"]["why"]) == ("ok", "b/y/pkg/test_k.py")
    assert claims["pkg.test_k"].get("match") == "b/y/pkg/test_k.py"
    assert claims["pkg.test_k::test_near"]["status"] == "ok"


@pytest.mark.parametrize(("guide", "files", "want"), [
    ("b/AGENTS.md", ["b/y/pkg/test_k.py", "pkg/test_k.py"], "pkg/test_k.py"),
    ("z/AGENTS.md", ["pkg/test_k.py", "z/pkg/test_k.py"], "z/pkg/test_k.py"),
    ("AGENTS.md", ["pkg/test_k/__init__.py", "vendor/pkg/test_k.py"], "pkg/test_k/__init__.py"),
    ("b/AGENTS.md", ["a/x/pkg/test_k.py", "b/y/pkg/test_k/__init__.py"], "b/y/pkg/test_k/__init__.py"),
], ids=["a-root-before-a-nearer-copy", "the-nearer-of-two-roots", "a-package-at-a-root-before-a-module-below", "a-nearer-package-before-a-module"])
def test_a_copy_at_an_import_root_comes_first_then_the_nearest_in_either_form(tmp_path, capsys, guide, files, want):
    assert _scan(_tree(tmp_path, guide, "pkg.test_k", dict.fromkeys(files, "")), capsys)[1]["pkg.test_k"]["match"] == want


@pytest.mark.parametrize(("guide", "files", "want"), [
    ("b/AGENTS.md", ["a/x/pkg/__init__.py", "b/y/pkg/__init__.py"],
     ("unresolved", "no module pkg.test_k at an import root; package pkg is only in b/y/pkg/, which may not be the one imported")),
    ("z/AGENTS.md", ["pkg/__init__.py", "z/pkg/__init__.py"], ("fail", "package pkg (z/pkg/) has no module test_k")),
], ids=["only-deeper", "at-two-roots"])
def test_the_reason_of_a_missing_module_names_the_nearest_package(tmp_path, capsys, guide, files, want):
    claim = _scan(_tree(tmp_path, guide, "pkg.test_k", dict.fromkeys(files, "")), capsys)[1]["pkg.test_k"]
    assert (claim["status"], claim["why"]) == want


def test_deleting_the_nearest_copy_fails_the_baseline_though_a_farther_one_is_left(tmp_path, capsys):
    root, base = _tree(tmp_path / "r", "b/AGENTS.md", "pkg.test_k", COPIES), tmp_path / "base.json"
    _scan(root, capsys, "--out", str(base))
    (root / "b/y/pkg/test_k.py").unlink()
    code, claims = _scan(root, capsys, "--fail-on", "fail", "--baseline", str(base))
    assert code == 1 and (claims["pkg.test_k"]["status"], claims["pkg.test_k"]["match"]) == ("fail_regressed", "b/y/pkg/test_k.py")
    assert claims["pkg.test_k"]["why"].startswith("resolved at the baseline to b/y/pkg/test_k.py, which the tree no longer holds; resolves now to a/x/pkg/test_k.py; ")
