# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1880: a Markdown link to a tracked doc the scan does not read is named in ``referenced_unscanned``.

The list is the one of #1731 (contract §8): a code span and a link to the same doc give the same entry.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repo_eval_fixture import cli_parser, git

MANIFEST = """schema: repo_manifest.v1
id: link-hint
source: {url: https://github.com/example/link-hint}
guidance:
  globs: ["**/AGENTS.md"]
"""
CONTRIBUTING = "# Contributing\n\nRun `python tools/gone.py` before a PR.\n"
NO_CLAIMS = {"ok": 0, "unresolved": 0, "fail": 0, "total": 0}  # the counts of an empty doc (#1753)


def _repo(root: Path, files: dict[str, str]) -> Path:
    for rel, text in {".github/dokimi/repo.yaml": MANIFEST, **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _data(root: Path, capsys) -> dict:
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest", str(root / ".github/dokimi/repo.yaml"),
                                      "--json"])
    args.func(args)
    return json.loads(capsys.readouterr().out)["data"]


def _listed(root: Path, capsys) -> list[dict]:
    return _data(root, capsys)["referenced_unscanned"]


def test_a_link_and_a_code_span_name_the_same_doc(tmp_path, capsys):
    named = [{"file": "CONTRIBUTING.md", "named_by": ["AGENTS.md:3"],
              "counts": {"ok": 0, "unresolved": 1, "fail": 0, "total": 1}}]  # its `python tools/gone.py`
    link = "# AGENTS.md\n\nBuild and test steps: [the contributing guide](CONTRIBUTING.md).\n"
    span = "# AGENTS.md\n\nBuild and test steps: `CONTRIBUTING.md`.\n"
    assert _listed(_repo(tmp_path / "link", {"AGENTS.md": link, "CONTRIBUTING.md": CONTRIBUTING}), capsys) == named
    assert _listed(_repo(tmp_path / "span", {"AGENTS.md": span, "CONTRIBUTING.md": CONTRIBUTING}), capsys) == named


def test_the_link_leaves_the_report_claims_as_they_were(tmp_path, capsys):
    files = {"AGENTS.md": "# AGENTS.md\n\n[guide](CONTRIBUTING.md)\n", "CONTRIBUTING.md": CONTRIBUTING}
    data = _data(_repo(tmp_path, files), capsys)
    assert data["claims"] == [{"file": "AGENTS.md", "line": 3, "kind": "link", "claim": "CONTRIBUTING.md",
                               "status": "ok", "why": "resolves to CONTRIBUTING.md", "ctx": "[guide](CONTRIBUTING.md)",
                               "source": "framework"}]


@pytest.mark.parametrize("agents, extra, listed", [
    ("[g](CONTRIBUTING.md#build)\n", {"CONTRIBUTING.md": ""}, ["CONTRIBUTING.md"]),  # an anchor of another doc
    ("[g](AGENTS.md#build)\n", {"CONTRIBUTING.md": ""}, []),  # the same file, named
    ("[g](docs/)\n", {"docs/README.md": ""}, []),  # a directory
    ("[g](docs)\n", {"docs/README.md": ""}, []),  # a directory, without the slash
    ("[g](CONTRIBUTING.md)\n", {"CONTRIBUTING.md": "", "sub/AGENTS.md": "- `none`\n"}, ["CONTRIBUTING.md"]),
    ("[g](sub/AGENTS.md)\n", {"sub/AGENTS.md": "- `none`\n"}, []),  # scanned through guidance.globs
    ("[g](tools/run.sh)\n", {"tools/run.sh": "echo\n"}, []),  # not Markdown
])
def test_the_shapes_of_a_link(tmp_path, capsys, agents, extra, listed):
    data = _data(_repo(tmp_path, {"AGENTS.md": agents, **extra}), capsys)
    assert [x["file"] for x in data["referenced_unscanned"]] == listed


def test_a_link_to_a_doc_the_manifest_scans_names_nothing(tmp_path, capsys):
    root = _repo(tmp_path, {"AGENTS.md": "[g](CONTRIBUTING.md)\n", "CONTRIBUTING.md": ""})
    (root / ".github/dokimi/repo.yaml").write_text(MANIFEST + '  also_scan: ["CONTRIBUTING.md"]\n', encoding="utf-8")
    assert _listed(root, capsys) == []


def test_a_link_in_a_nested_guidance_file_is_read_from_its_directory(tmp_path, capsys):
    files = {"AGENTS.md": "- none\n", "pkg/AGENTS.md": "[g](docs/guide.md)\n", "pkg/docs/guide.md": "",
             "docs/guide.md": ""}
    assert _listed(_repo(tmp_path, files), capsys) == [
        {"file": "pkg/docs/guide.md", "named_by": ["pkg/AGENTS.md:1"], "counts": NO_CLAIMS}]


def test_a_link_to_a_symlinked_directory_names_the_real_file_only_once_through_it(tmp_path, capsys):
    root = _repo(tmp_path, {"AGENTS.md": "[g](alias/README.md) and [d](alias/)\n", "docs/README.md": ""})
    (root / "alias").symlink_to("docs", target_is_directory=True)
    assert _listed(root, capsys) == [{"file": "docs/README.md", "named_by": ["AGENTS.md:1"], "counts": NO_CLAIMS}]


@pytest.mark.parametrize("agents, extra", [
    ("[g](MISSING.md)\n", {"CONTRIBUTING.md": ""}),  # no such file
    ("[g](docs/CONTRIBUTING.md)\n", {"CONTRIBUTING.md": ""}),  # a tracked doc of that name elsewhere
])
def test_a_broken_link_names_nothing(tmp_path, capsys, agents, extra):
    data = _data(_repo(tmp_path, {"AGENTS.md": agents, **extra}), capsys)
    assert [c["status"] for c in data["claims"] if c["kind"] == "link"] != ["ok"]
    assert data["referenced_unscanned"] == []


def test_a_link_to_a_directory_named_like_a_doc_names_nothing(tmp_path, capsys):
    root = _repo(tmp_path, {"AGENTS.md": "[g](docs.md) and [h](docs.md/)\n", "docs.md/README.md": ""})
    assert _listed(root, capsys) == []


def test_a_link_through_a_symlink_to_a_file_outside_the_listing_names_nothing(tmp_path, capsys):
    root = _repo(tmp_path, {"AGENTS.md": "[g](alias.md)\n", ".gitignore": "build/\n", "build/real.md": ""})
    (root / "alias.md").symlink_to("build/real.md")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    assert (root / "build/real.md").exists() and "build/real.md" not in git(root, "ls-files")
    data = _data(root, capsys)
    assert [c["status"] for c in data["claims"] if c["kind"] == "link"] == ["ok"]
    assert data["referenced_unscanned"] == []


def test_links_and_spans_to_one_doc_are_sorted_and_not_repeated(tmp_path, capsys):
    agents = "[a](CONTRIBUTING.md) and `CONTRIBUTING.md`\n\n[b](CONTRIBUTING.md#x)\n"
    root = _repo(tmp_path, {"AGENTS.md": agents, "CONTRIBUTING.md": ""})
    assert _listed(root, capsys) == [
        {"file": "CONTRIBUTING.md", "named_by": ["AGENTS.md:1", "AGENTS.md:3"], "counts": NO_CLAIMS}]
