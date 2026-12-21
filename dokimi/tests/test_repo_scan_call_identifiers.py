# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1882 (point 1): a backticked call ``name(...)`` is checked as the identifier ``name``.

`is_patched` and `get_version` are defined in `pkg/__init__.py` (the first scan) or renamed there (the second);
a dotted name (`pkg.is_patched`) is read by `test_repo_scan_dotted_identifiers.py` (#1922).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repo_eval_fixture import cli_parser

MANIFEST = ".github/dokimi/repo.yaml"
BASE = {
    MANIFEST: "schema: repo_manifest.v1\nid: call-repro\nsource: {url: https://github.com/example/call-repro}\n"
              'guidance:\n  globs: ["**/AGENTS.md"]\n',
    ".dokimi/scan.toml": 'identifiers = "fail"\n',
}
CODE = "def is_patched():\n    return False\n\n\ndef get_version(x, y):\n    return x\n"
RENAMED = CODE.replace("is_patched", "is_patched_v2").replace("get_version", "get_version_v2")


def _scan(tmp_path: Path, code: str, agents: str, capsys) -> list[tuple[int, str, str]]:
    for rel, text in {**BASE, "pkg/__init__.py": code, "AGENTS.md": agents}.items():
        path = tmp_path / "repo" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    args = cli_parser().parse_args(["repo", "scan", str(tmp_path / "repo"), "--manifest", MANIFEST, "--json"])
    try:
        args.func(args)
    except SystemExit:
        pass
    data = json.loads(capsys.readouterr().out)["data"]
    return [(c["line"], c["claim"], c["status"]) for c in data["claims"] if c["kind"] == "identifier"]


@pytest.mark.parametrize(("code", "status"), [(CODE, "ok"), (RENAMED, "fail")], ids=["defined", "renamed"])
def test_a_call_span_is_the_claim_of_its_name(tmp_path, capsys, code, status):
    agents = "- `is_patched` reports it.\n- `is_patched()` reports it.\n- `get_version(x, y)` gives it.\n"
    assert _scan(tmp_path, code, agents, capsys) == [(1, "is_patched", status), (2, "is_patched", status),
                                                     (3, "get_version", status)]


@pytest.mark.parametrize("bazel", [False, True], ids=["no-bazel", "bazel"])
def test_a_call_with_a_label_argument_is_the_claim_of_its_name(tmp_path, capsys, bazel):
    if bazel:
        (tmp_path / "repo").mkdir()
        (tmp_path / "repo" / "MODULE.bazel").write_text("", encoding="utf-8")
    assert _scan(tmp_path, RENAMED, '- `get_version("//src:version")` gives it.\n', capsys) == [
        (1, "get_version", "fail")]


@pytest.mark.parametrize("span", ['get_version(")", x)', 'get_version("(", x)', "get_version('\")', x)",
                                  'get_version("a\\"(", x)'])
def test_a_parenthesis_inside_a_quoted_argument_is_not_a_delimiter(tmp_path, capsys, span):
    assert _scan(tmp_path, RENAMED, f"- `{span}` gives it.\n", capsys) == [(1, "get_version", "fail")]


@pytest.mark.parametrize("span", ['get_version("(") + other(")")', 'get_version(")") + other("(")',
                                  'get_version("\\")") x'])
def test_a_quoted_parenthesis_does_not_close_a_call_into_a_compound_expression(tmp_path, capsys, span):
    assert _scan(tmp_path, RENAMED, f"- `{span}` gives it.\n", capsys) == []


@pytest.mark.parametrize("span", [
    "is_patched(", "is_patched() extra", "is_patched()()", "is_patched(x)(y)", "is_patched((x)", "(x)", "()",
    "dlopen(..., RTLD_GLOBAL)", "print()",
])
def test_a_span_that_is_not_a_call_of_a_name_gives_no_claim(tmp_path, capsys, span):
    # Test-narrowed: `pkg.is_patched()` and `pkg.is_patched` now give claims (#1922), pinned in test_repo_scan_dotted_identifiers.py.
    assert _scan(tmp_path, RENAMED, f"- `{span}` reports it.\n", capsys) == []


def test_a_call_of_a_scoped_name_is_the_claim_of_the_scoped_name(tmp_path, capsys):
    # Test-narrowed: `std` is no namespace this tree declares, so the claim is unresolved, not fail (#2106).
    assert _scan(tmp_path, CODE, "- `std::gone_move(x)` and `std::gone_move` differ.\n", capsys) == [
        (1, "std::gone_move", "unresolved"), (1, "std::gone_move", "unresolved")]
