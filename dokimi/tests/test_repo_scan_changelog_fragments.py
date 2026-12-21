# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2112: a changelog fragment a doc names, which a release deletes, does not fail a ``--baseline`` scan and is not listed as unscanned.

Contract: repo-evaluation-contract.md, "`--baseline FILE` reads an earlier report" (the changelog fragment sentence), and the
``referenced_unscanned`` paragraph.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.repos.l0.config import apply_baseline
from dokimi.repos.l0.fragments import fragment_dirs, fragment_note, is_fragment

MANIFEST = ("schema: repo_manifest.v1\nid: toy\nsource: {url: https://example.invalid/toy}\nguidance:\n"
            "  instructions: all\n  also_scan:\n    - changelog.d/README.md\n")
TOWNCRIER = '[tool.towncrier]\ndirectory = "changelog.d"\nfilename = "CHANGELOG.md"\n'
NOTE = "a changelog fragment of changelog.d/ ({}), which a release deletes"
README = ("### Changelog fragments\n\nA fragment is named `<PR number>.<type>.md`, for example `123.fixed.md`.\n"
          "For several entries of one type, number them: `124.added.1.md`.\n")
AGENTS = "# AGENTS.md\n\n- Add a fragment to `changelog.d/`, see `changelog.d/README.md`.\n"


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _scan(capsys, root: Path, *argv: str) -> tuple[int, dict]:
    args = build_parser().parse_args(["repo", "scan", str(root), "--manifest", ".github/dokimi/repo.yaml", *argv, "--json"])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)["data"]


def _by_claim(data: dict) -> dict[str, dict]:
    return {c["claim"]: c for c in data["claims"]}


def _release(tmp_path: Path, capsys, config: dict[str, str], named: str, extra: dict[str, str] | None = None) -> tuple[int, dict]:
    """Scan a tree whose ``changelog.d/README.md`` names ``named`` (from its own directory), delete the file it resolved to,
    and scan again with the first report as the baseline."""
    files = {".github/dokimi/repo.yaml": MANIFEST, "AGENTS.md": AGENTS, "changelog.d/README.md": f"See `{named}`.\n",
             "changelog.d/123.fixed.md": "Fixed.\n", **config, **(extra or {})}
    root = _write(tmp_path / "r", files)
    base = tmp_path / "base.json"
    claim = _by_claim(_scan(capsys, root, "--out", str(base))[1])[named]
    assert claim["status"] == "ok"
    (root / claim["match"]).unlink()
    return _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))


def test_the_release_that_deletes_the_example_fragments_exits_0_and_notes_them(tmp_path, capsys):
    files = {".github/dokimi/repo.yaml": MANIFEST, "pyproject.toml": TOWNCRIER, "CHANGELOG.md": "# Changelog\n",
             "changelog.d/123.fixed.md": "Fixed a crash.\n", "changelog.d/124.added.1.md": "Added a flag.\n",
             "changelog.d/README.md": README, "AGENTS.md": AGENTS}
    root = _write(tmp_path / "r", files)
    base = tmp_path / "before.json"
    code, before = _scan(capsys, root, "--out", str(base))
    assert code == 0 and before["referenced_unscanned"] == []
    for name in ("123.fixed.md", "124.added.1.md"):
        (root / "changelog.d" / name).unlink()
    _write(root, {"CHANGELOG.md": "# Changelog\n\n## 1.0\n\n- Fixed a crash (#123)\n- Added a flag (#124)\n"})
    code, after = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    claims = _by_claim(after)
    assert code == 0 and after["baseline"]["new"] == 0 and after["counts"]["fail"] == 0
    for name in ("123.fixed.md", "124.added.1.md"):
        assert claims[name]["status"] == "unresolved"
        assert claims[name]["why"].startswith(f"resolved at the baseline (changelog.d/{name}), "
                                              + NOTE.format("pyproject.toml [tool.towncrier] directory") + "; tried ")


def test_a_fragment_named_and_not_scanned_is_not_listed_and_the_readme_still_is(tmp_path, capsys):
    manifest = MANIFEST.replace("  also_scan:\n    - changelog.d/README.md\n", "")
    files = {".github/dokimi/repo.yaml": manifest, "pyproject.toml": TOWNCRIER, "changelog.d/123.fixed.md": "Fixed.\n",
             "changelog.d/README.md": README, "AGENTS.md": "- See `changelog.d/README.md` and `changelog.d/123.fixed.md`.\n"}
    data = _scan(capsys, _write(tmp_path / "r", files))[1]
    assert [r["file"] for r in data["referenced_unscanned"]] == ["changelog.d/README.md"]


@pytest.mark.parametrize("config, source", [
    ({"pyproject.toml": '[tool.scriv]\nfragment_directory = "changelog.d"\n'}, "pyproject.toml [tool.scriv] fragment_directory"),
    ({"towncrier.toml": '[tool.towncrier]\ndirectory = "./changelog.d/"\n'}, "towncrier.toml [tool.towncrier] directory"),
], ids=["scriv", "towncrier-toml"])
def test_scriv_and_towncrier_toml_declare_the_directory_too(tmp_path, capsys, config, source):
    code, data = _release(tmp_path, capsys, config, "123.fixed.md")
    claim = _by_claim(data)["123.fixed.md"]
    assert code == 0 and claim["status"] == "unresolved" and NOTE.format(source) in claim["why"]


@pytest.mark.parametrize("config, named, extra", [
    ({"pyproject.toml": TOWNCRIER}, "sub/1.fixed.md", {"changelog.d/sub/1.fixed.md": "x\n"}),
    ({"pyproject.toml": TOWNCRIER}, "docs/notes.md", {"docs/notes.md": "x\n"}),
    ({"pyproject.toml": "[tool.towncrier]\nfilename = 'CHANGELOG.md'\n"}, "123.fixed.md", None),
    ({"pyproject.toml": "[tool.towncrier\ndirectory = 'changelog.d'\n"}, "123.fixed.md", None),
    ({"pyproject.toml": "[tool.towncrier]\ndirectory = 3\n"}, "123.fixed.md", None),
    ({"pyproject.toml": "x = " + "[" * 5000 + "]" * 5000 + "\n[tool.towncrier]\ndirectory = 'changelog.d'\n"},
     "123.fixed.md", None),
], ids=["subdirectory", "outside", "no-directory-key", "not-toml", "directory-a-number", "nested-too-deep"])
def test_a_file_that_is_no_fragment_of_a_declared_directory_still_fails(tmp_path, capsys, config, named, extra):
    code, data = _release(tmp_path, capsys, config, named, extra)
    claim = _by_claim(data)[named]
    assert code == 1 and claim["status"] == "fail_regressed" and "changelog fragment" not in claim["why"]


class _Tree:
    def __init__(self, files: dict[str, str]):
        self._files = files

    def files(self) -> list[str]:
        return list(self._files)

    def read_text(self, path: str) -> str:
        return self._files[path]


@pytest.mark.parametrize("config, path", [
    (TOWNCRIER, "changelog.d/README.md"), (TOWNCRIER, "changelog.d/readme.rst"), (TOWNCRIER, "changelog.d/README"),
    (TOWNCRIER, "changelog.d/sub/1.fixed.md"), (TOWNCRIER, "changelog.d"), (TOWNCRIER, "docs/1.fixed.md"),
    (TOWNCRIER + 'template = "changelog.d/template.jinja"\n', "changelog.d/template.jinja"),
    ('[tool.scriv]\nfragment_directory = "changelog.d"\nnew_fragment_template = "file: new.md.j2"\n', "changelog.d/new.md.j2"),
    ('[tool.scriv]\nformat = "md"\nfragment_directory = "changelog.d"\nnew_fragment_template = "file: new.${config:format}.j2"\n',
     "changelog.d/new.md.j2"),
    ('[tool.towncrier]\ndirectory = "."\n', "1.fixed.md"),
    ('[tool.towncrier]\ndirectory = "../elsewhere"\n', "../elsewhere/1.fixed.md"),
    ("x = 1" + "0" * 5000 + '\n[tool.towncrier]\ndirectory = "changelog.d"\n', "changelog.d/1.fixed.md"),
], ids=["readme", "readme-lower-case", "readme-no-extension", "subdirectory", "the-directory", "outside", "towncrier-template",
        "scriv-template", "scriv-template-format", "root-directory", "above-the-root", "integer-past-the-digit-limit"])
def test_a_path_that_is_no_fragment_gets_no_note(config, path):
    assert fragment_note(fragment_dirs(_Tree({"pyproject.toml": config})))(path) is None


def test_a_deleted_directory_a_fragment_directory_doc_names_still_fails(tmp_path, capsys):
    root = _write(tmp_path / "r", {".github/dokimi/repo.yaml": MANIFEST, "pyproject.toml": TOWNCRIER, "AGENTS.md": AGENTS,
                                   "changelog.d/README.md": "See `examples/`.\n", "changelog.d/examples/guide.md": "x\n"})
    base = tmp_path / "base.json"
    assert _by_claim(_scan(capsys, root, "--out", str(base))[1])["examples/"]["match"] == "changelog.d/examples"
    shutil.rmtree(root / "changelog.d" / "examples")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    claim = _by_claim(data)["examples/"]
    assert code == 1 and claim["status"] == "fail_regressed" and data["baseline"]["new"] == 1
    assert "changelog fragment" not in claim["why"]


def _occurrence(path: str) -> dict:
    return {"file": "README.md", "line": 1, "kind": "path", "claim": "run.py", "status": "ok", "why": path, "match": path,
            "source": "framework"}


def test_a_duplicate_name_keeps_the_file_each_occurrence_meant():
    baseline = {"claims": [_occurrence("changelog.d/run.py"), _occurrence("src/run.py")]}
    gone = {"file": "README.md", "line": 1, "kind": "path", "claim": "run.py", "status": "unresolved", "why": "tried", "source": "framework"}
    payload = {"claims": [dict(gone), dict(gone, line=2)], "counts": {"fail": 0, "unresolved": 2}}
    dirs = fragment_dirs(_Tree({"pyproject.toml": TOWNCRIER}))
    block = apply_baseline(payload, baseline, "base.json", fragment=fragment_note(dirs))
    assert [c["status"] for c in payload["claims"]] == ["unresolved", "fail_regressed"]
    assert block["new"] == 1 and payload["claims"][0]["why"].startswith("resolved at the baseline (changelog.d/run.py), ")


def test_a_repeated_mention_of_a_deleted_fragment_does_not_reuse_its_baseline_occurrence():
    baseline = {"claims": [_occurrence("changelog.d/run.py")]}
    gone = {"file": "README.md", "line": 1, "kind": "path", "claim": "run.py", "status": "unresolved", "why": "tried", "source": "framework"}
    payload = {"claims": [dict(gone), dict(gone, line=2)], "counts": {"fail": 0, "unresolved": 2}}
    dirs = fragment_dirs(_Tree({"pyproject.toml": TOWNCRIER}))
    block = apply_baseline(payload, baseline, "base.json", fragment=fragment_note(dirs))
    assert [c["status"] for c in payload["claims"]] == ["unresolved", "unresolved"]
    assert block["new"] == 0 and payload["counts"]["fail"] == 0


def test_a_new_mention_that_resolves_takes_the_occurrence_the_kept_fragment_matched_not_a_deleted_file_s():
    baseline = {"claims": [_occurrence("changelog.d/run.py"), _occurrence("src/run.py")]}
    gone = {"file": "README.md", "line": 1, "kind": "path", "claim": "run.py", "status": "unresolved", "why": "tried", "source": "framework"}
    added = dict(gone, line=3, status="ok", why="docs/run.py", match="docs/run.py")
    payload = {"claims": [dict(gone), dict(gone, line=2), added], "counts": {"fail": 0, "unresolved": 2}}
    dirs = fragment_dirs(_Tree({"pyproject.toml": TOWNCRIER}))
    block = apply_baseline(payload, baseline, "base.json", fragment=fragment_note(dirs))
    assert [c["status"] for c in payload["claims"]] == ["unresolved", "fail_regressed", "ok"]
    assert block["new"] == 1 and payload["claims"][1]["why"].startswith("resolved at the baseline (src/run.py), ")


def test_a_template_one_tool_names_is_no_fragment_of_the_directory_another_declares():
    config = ('[tool.towncrier]\ndirectory = "changelog.d"\ntemplate = "changelog.d/template.md"\n'
              '[tool.scriv]\nfragment_directory = "changelog.d"\n')
    dirs = fragment_dirs(_Tree({"pyproject.toml": config}))
    assert fragment_note(dirs)("changelog.d/template.md") is None and not is_fragment("changelog.d/template.md", dirs)
    assert is_fragment("changelog.d/1.fixed.md", dirs)


@pytest.mark.parametrize("config", [
    "[tool.towncrier]\ndirectory = 'changelog.d'\ntemplate = 'changelog.d\\template.md'\n",
    "[tool.scriv]\nfragment_directory = 'changelog.d'\nnew_fragment_template = 'file: changelog.d\\new.md.j2'\n",
], ids=["towncrier", "scriv"])
def test_a_template_written_with_a_backslash_is_no_fragment(config):
    dirs = fragment_dirs(_Tree({"pyproject.toml": config}))
    path = "changelog.d/template.md" if "towncrier" in config else "changelog.d/new.md.j2"
    assert fragment_note(dirs)(path) is None


@pytest.mark.parametrize("setting, excluded", [
    ("file: ./changelog.d/new.md.j2", True), ("file: ./new.md.j2", False), ("changelog.d/new.md.j2", False),
    ("file: new.md.j2", True),
], ids=["from-the-root", "dot-is-the-root-not-the-directory", "not-a-file-setting", "in-the-directory"])
def test_a_scriv_template_is_excluded_only_where_scriv_looks_it_up(setting, excluded):
    config = f'[tool.scriv]\nfragment_directory = "changelog.d"\nnew_fragment_template = "{setting}"\n'
    assert is_fragment("changelog.d/new.md.j2", fragment_dirs(_Tree({"pyproject.toml": config}))) is not excluded


def test_a_file_directly_in_the_directory_is_a_fragment_beside_its_template():
    dirs = fragment_dirs(_Tree({"pyproject.toml": TOWNCRIER + 'template = "changelog.d/template.jinja"\n'}))
    assert fragment_note(dirs)("changelog.d/2.added.md") == NOTE.format("pyproject.toml [tool.towncrier] directory")
