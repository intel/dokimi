# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1973: a refused ``--manifest`` or ``--suite`` exits 1 before the output directory or the batch lock exists."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from dokimi import cli
from tests import cli_faults as faults
from tests.cli_refusal import refusal

FILE_FAULTS = ("missing", "directory", "unreadable", "dangling-link", "link-out-of-root")
MANIFEST_FAULTS = (*FILE_FAULTS, "empty", "invalid-utf8", "truncated-json", "json-list", "json-null", "json-string")
CASES = {
    ("eval check", "--suite"): FILE_FAULTS,
    ("repo run", "--manifest"): MANIFEST_FAULTS,
    ("repo run", "--suite"): FILE_FAULTS,
}


def _case(command: str, option: str, fault: str) -> faults.Case:
    param = next(p for p in faults.path_params()[command] if p.name == option)
    found = [c for c in faults.cases(param) if c.fault == fault]
    if not found:
        pytest.skip(f"{fault} is not made on this platform")
    return found[0]


@pytest.mark.parametrize(
    ("command", "option", "fault"),
    [(c, o, f) for (c, o), kinds in CASES.items() for f in kinds],
    ids=lambda v: str(v),
)
def test_a_refused_manifest_or_suite_leaves_no_output_directory(command: str, option: str, fault: str) -> None:
    result = faults.run(command, _case(command, option, fault))
    assert result.code == 1, result.err
    assert result.left == []


def _repo(root: Path) -> None:
    git = shutil.which("git")
    assert git
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run([git, "init", "-q", str(root)], check=True, capture_output=True, env=env)
    for name, text in faults.ROOT_FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    (root / "manifest.json").write_text(faults._RUNNABLE_MANIFEST, encoding="utf-8")


def _listing(path: Path) -> dict[str, bytes | None]:
    return {str(p.relative_to(path)): (p.read_bytes() if p.is_file() else None) for p in sorted(path.rglob("*"))}


def test_a_bad_suite_leaves_an_existing_batch_as_it_was(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, out = tmp_path / "root", tmp_path / "out"
    _repo(root)
    batch = out / "b"
    (batch / "_eval" / "content").mkdir(parents=True)
    (batch / "_eval" / "batch.json").write_text('{"tree": "earlier"}', encoding="utf-8")
    (batch / "_eval" / "content" / "grade.py").write_text("# earlier export\n", encoding="utf-8")
    (batch / "cell").mkdir()
    (batch / "cell" / "result.json").write_text("{}", encoding="utf-8")
    before = _listing(out)
    argv = ["dokimi", "repo", "run", "--manifest", "manifest.json", "--suite", "missing-suite.toml",
            "--arm", "guidance:none", "--model", "x", "--out-dir", str(out), "--name", "b", "--bin", sys.executable, "."]
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "argv", argv)
    with refusal() as outcome:
        cli.main()
    assert outcome.code == 1, outcome.err
    assert _listing(out) == before
