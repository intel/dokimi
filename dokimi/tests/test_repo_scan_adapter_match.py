# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1950: a ``pytest_path`` claim (and a ``pytest_module`` or ``cmake_src`` one) records the file it resolved to (``match``), so ``--baseline`` fails it once that file is gone.

Contract: repo-evaluation-contract.md, "`--baseline FILE` reads an earlier report" (the ``match`` sentences).
"""

from __future__ import annotations

import json
from pathlib import Path

from dokimi.cli import build_parser

MANIFEST = "schema: repo_manifest.v1\nid: toy\nsource: {url: https://example.invalid/toy}\nguidance:\n  instructions: all\n"
TREE = {".github/dokimi/repo.yaml": MANIFEST, "pyproject.toml": "[tool.pytest.ini_options]\n", "tests/test_a.py": "", "sub/tests/test_a.py": "",
        "sub/AGENTS.md": "```bash\npytest tests/test_a.py\n```\n"}


def _tree(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _scan(capsys, root: Path, *argv: str) -> tuple[int, dict]:
    args = build_parser().parse_args(["repo", "scan", str(root), "--manifest", ".github/dokimi/repo.yaml", *argv, "--json"])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)["data"]


def _pytest_path(data: dict) -> dict:
    return next(c for c in data["claims"] if c["kind"] == "pytest_path")


def test_deleting_the_test_file_a_pytest_command_meant_fails_though_another_file_has_the_path(tmp_path, capsys):
    root, base = _tree(tmp_path / "r", TREE), tmp_path / "before.json"
    claim = _pytest_path(_scan(capsys, root, "--out", str(base))[1])
    assert (claim["status"], claim["why"], claim["match"]) == ("ok", "sub/tests/test_a.py", "sub/tests/test_a.py")
    (root / "sub/tests/test_a.py").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    claim = _pytest_path(data)
    assert code == 1 and data["baseline"]["new"] == 1 and (claim["status"], claim["match"]) == ("fail_regressed", "sub/tests/test_a.py")
    assert claim["why"].startswith("resolved at the baseline to sub/tests/test_a.py, which the tree no longer holds; resolves now to tests/test_a.py; ")


def test_a_pytest_path_whose_file_is_still_there_is_no_failure_with_a_baseline(tmp_path, capsys):
    root, base = _tree(tmp_path / "r", TREE), tmp_path / "before.json"
    _scan(capsys, root, "--out", str(base))
    (root / "tests/test_a.py").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    assert code == 0 and data["baseline"]["new"] == 0 and _pytest_path(data)["status"] == "ok"


def test_a_pytest_path_with_a_brace_or_a_glob_records_no_single_match(tmp_path, capsys):
    files = {**TREE, "sub/AGENTS.md": "```bash\npytest tests/{test_a,test_b}.py\npytest tests/*.py\n```\n", "sub/tests/test_b.py": ""}
    claims = [c for c in _scan(capsys, _tree(tmp_path / "r", files))[1]["claims"] if c["kind"] == "pytest_path"]
    assert [(c["claim"], c["status"]) for c in claims] == [("tests/{test_a,test_b}.py", "ok"), ("tests/*.py", "ok")]
    assert ["match" in c for c in claims] == [False, False]


def test_a_baseline_without_match_reads_the_ok_pytest_path_claim_as_it_reads_a_path_claim(tmp_path, capsys):
    root, base = _tree(tmp_path / "r", TREE), tmp_path / "before.json"
    _scan(capsys, root, "--out", str(base))
    report = json.loads(base.read_text(encoding="utf-8"))
    for claim in report["claims"]:
        claim.pop("match", None)
    base.write_text(json.dumps(report), encoding="utf-8")
    (root / "sub/tests/test_a.py").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    assert code == 1 and data["baseline"]["new"] == 1 and _pytest_path(data)["status"] == "fail_regressed"


def _meant_file_deleted(capsys, tmp_path: Path, files: dict[str, str], kind: str) -> tuple[dict, int, dict]:
    """The ``kind`` claim at the baseline, then the scan with ``--baseline`` after its ``match`` is deleted: the exit code and the claim now."""
    root, base = _tree(tmp_path / "r", {".github/dokimi/repo.yaml": MANIFEST, **files}), tmp_path / "before.json"
    before = next(c for c in _scan(capsys, root, "--out", str(base))[1]["claims"] if c["kind"] == kind)
    (root / before["match"]).unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    return before, code, next(c for c in data["claims"] if c["kind"] == kind)


def test_a_pytest_pyargs_module_deleted_while_a_copy_below_another_directory_has_the_name_fails(tmp_path, capsys):
    files = {"pyproject.toml": "[tool.pytest.ini_options]\n", "pkg/AGENTS.md": "```bash\npytest --pyargs mod.tests\n```\n",
             "pkg/mod/__init__.py": "", "pkg/mod/tests/__init__.py": "", "mod/__init__.py": "", "mod/tests/__init__.py": ""}
    before, code, now = _meant_file_deleted(capsys, tmp_path, files, "pytest_module")
    assert (before["status"], before["why"] == before["match"]) == ("ok", True)
    assert code == 1 and now["status"] == "fail_regressed" and now["match"] == before["match"]


def test_a_cmake_source_directory_whose_cmakelists_is_deleted_while_another_base_has_one_fails(tmp_path, capsys):
    files = {"CMakeLists.txt": "project(top)\n", "pkg/AGENTS.md": "```bash\ncmake -S sub -B build\n```\n", "pkg/sub/CMakeLists.txt": "project(a)\n",
             "sub/CMakeLists.txt": "project(b)\n"}
    before, code, now = _meant_file_deleted(capsys, tmp_path, files, "cmake_src")
    assert (before["status"], before["match"]) == ("ok", "pkg/sub/CMakeLists.txt")
    assert code == 1 and now["status"] == "fail_regressed" and now["match"] == "pkg/sub/CMakeLists.txt"
    assert "resolves now to sub/CMakeLists.txt" in now["why"]
