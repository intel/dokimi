# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1922: a backticked dotted name whose first segment is a package or module of the tree is checked against it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repo_eval_fixture import cli_parser

MANIFEST = ".github/dokimi/repo.yaml"
BASE = {
    MANIFEST: "schema: repo_manifest.v1\nid: dotted-repro\nsource: {url: https://github.com/example/dotted-repro}\n"
              'guidance:\n  globs: ["**/AGENTS.md"]\n',
    ".dokimi/scan.toml": 'identifiers = "fail"\n',
}
CODE = "def is_patched():\n    return False\n"
RENAMED = CODE.replace("is_patched", "is_patched_v2")


def _scan(tmp_path: Path, capsys, files: dict[str, str], agents: str, *extra: str) -> tuple[int, list[dict]]:
    for rel, text in {**BASE, **files, "AGENTS.md": agents}.items():
        path = tmp_path / "repo" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    args = cli_parser().parse_args(["repo", "scan", str(tmp_path / "repo"), "--manifest", MANIFEST, "--json", *extra])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    data = json.loads(capsys.readouterr().out)["data"]
    return code, [c for c in data["claims"] if c["kind"] == "identifier"]


def _verdicts(tmp_path, capsys, files, agents, *extra):
    return [(c["line"], c["claim"], c["status"]) for c in _scan(tmp_path, capsys, files, agents, *extra)[1]]


@pytest.mark.parametrize(("code", "status"), [(CODE, "ok"), (RENAMED, "fail")], ids=["defined", "renamed"])
def test_a_dotted_name_of_a_package_of_the_tree_is_checked_as_its_last_segment(tmp_path, capsys, code, status):
    agents = "- `pkg.is_patched` reports it.\n- `pkg.is_patched()` reports it.\n"
    assert _verdicts(tmp_path, capsys, {"pkg/__init__.py": code}, agents) == [
        (1, "pkg.is_patched", status), (2, "pkg.is_patched", status)]


def test_a_renamed_dotted_name_exits_as_a_renamed_bare_name_does(tmp_path, capsys):
    files = {"pkg/__init__.py": RENAMED}
    dotted, _ = _scan(tmp_path / "a", capsys, files, "- `pkg.is_patched` reports it.\n", "--fail-on", "fail")
    bare, _ = _scan(tmp_path / "b", capsys, files, "- `is_patched` reports it.\n", "--fail-on", "fail")
    assert dotted == bare != 0


@pytest.mark.parametrize("module", ["pkg/sub.py", "pkg/sub/__init__.py"])
def test_a_module_of_the_package_is_resolved_and_the_name_in_it_checked(tmp_path, capsys, module):
    files = {"pkg/__init__.py": "", module: CODE}
    assert _verdicts(tmp_path, capsys, files, "- `pkg.sub.is_patched` and `pkg.sub.gone_name` differ.\n") == [
        (1, "pkg.sub.is_patched", "ok"), (1, "pkg.sub.gone_name", "fail")]


def test_a_module_part_the_tree_lacks_fails_with_both_paths_tried(tmp_path, capsys):
    files = {"pkg/__init__.py": "", "other.py": CODE}
    _, claims = _scan(tmp_path, capsys, files, "- `pkg.gone.is_patched` reports it.\n")
    assert [(c["status"], c["why"]) for c in claims] == [("fail", "pkg/gone.py or pkg/gone/__init__.py not in the tree")]


def test_a_name_the_package_file_defines_is_an_attribute_not_a_module(tmp_path, capsys):
    files = {"pkg/__init__.py": "class Klass:\n    def method(self):\n        pass\n"}
    assert _verdicts(tmp_path, capsys, files, "- `pkg.Klass.method` and `pkg.Klass.gone_method` differ.\n") == [
        (1, "pkg.Klass.method", "ok"), (1, "pkg.Klass.gone_method", "fail")]


@pytest.mark.parametrize("module", ["pkg/sub.py", "pkg/sub/__init__.py"])
def test_a_dotted_name_the_tree_holds_whole_as_a_module_is_ok(tmp_path, capsys, module):
    assert _verdicts(tmp_path, capsys, {"pkg/__init__.py": "", module: ""}, "- `pkg.sub` is the module.\n") == [
        (1, "pkg.sub", "ok")]


def test_a_top_level_module_is_a_head(tmp_path, capsys):
    files = {"mod.py": CODE}
    assert _verdicts(tmp_path, capsys, files, "- `mod.is_patched()` and `mod.gone_name` differ.\n") == [
        (1, "mod.is_patched", "ok"), (1, "mod.gone_name", "fail")]


def test_an_all_caps_last_segment_is_unresolved(tmp_path, capsys):
    assert _verdicts(tmp_path, capsys, {"pkg/__init__.py": ""}, "- `pkg.SOME_SETTING` is read.\n") == [
        (1, "pkg.SOME_SETTING", "unresolved")]


@pytest.mark.parametrize("span", ["github.head_ref", "os.path.join", "pkg-x.y", "pkg..x", "pkg.", ".pkg", "pkg.is-patched",
                                  "pkg.f(x).g", "pkg.1x"])
def test_a_span_that_is_not_a_dotted_name_of_a_package_of_the_tree_gives_no_claim(tmp_path, capsys, span):
    assert _verdicts(tmp_path, capsys, {"pkg/__init__.py": RENAMED}, f"- `{span}` reports it.\n") == []


def test_a_name_that_is_a_path_stays_a_path(tmp_path, capsys):
    _, claims = _scan(tmp_path, capsys, {"pkg/__init__.py": RENAMED, "pkg.py": ""}, "- `pkg.py` is a file.\n")
    assert claims == []
