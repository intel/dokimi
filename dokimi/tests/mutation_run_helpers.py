# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A run of ``scripts/mutate_changed.py`` on a toy repo, shared by the test files of that script."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "mutate_changed.py"


def load_script(name: str) -> ModuleType:
    """The script loaded by path under ``name`` (each test file keeps its own copy to patch)."""
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def mutation_run(
    mc: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, src: str, tests: str, cover: dict[int, list[str]],
    *flags: str, skipped: tuple[str, ...] = (), broken: tuple[str, ...] = (),
) -> tuple[int, dict]:
    """Run the script on a repo whose head adds ``dokimi/zz.py`` and its tests; returns (exit code, JSON report).

    ``cover`` (zz.py line -> covering test ids) stands in for the coverage pass: the suite's
    test environments have no coverage package, and covering_tests has its own test.
    ``skipped`` (left for lack of time) and ``broken`` (failing to collect) name candidate test
    files that import zz and did not run; they are written into the repo as well.
    """
    if not (tmp_path / ".git").exists():
        pkg = tmp_path / "dokimi" / "dokimi"
        pkg.mkdir(parents=True)
        (tmp_path / "dokimi" / "tests").mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        git(tmp_path, "init", "-q")
        git(tmp_path, "config", "user.email", "t@example.com")
        git(tmp_path, "config", "user.name", "t")
        git(tmp_path, "add", ".")
        git(tmp_path, "commit", "-qm", "base")
        (pkg / "zz.py").write_text(src, encoding="utf-8")
        (tmp_path / "dokimi" / "tests" / "test_zz.py").write_text(tests, encoding="utf-8")
        for name in (*skipped, *broken):
            (tmp_path / "dokimi" / name).write_text("from dokimi.zz import b\n", encoding="utf-8")
        git(tmp_path, "add", ".")
        git(tmp_path, "commit", "-qm", "head")
    monkeypatch.setattr(mc, "REPO", tmp_path)
    monkeypatch.setattr(mc, "PROJECT", tmp_path / "dokimi")
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    # ci/test.py sets PYTHONSAFEPATH=1: pytest in the copy would then import the installed dokimi, not its zz.py.
    monkeypatch.delenv("PYTHONSAFEPATH", raising=False)
    monkeypatch.setattr(mc, "PLUGINS", ["--disable-plugin-autoload"])  # a toy suite needs none: ~0.08 s a start

    def covering(work: Path, files: list[str], paths: list[str], budget: float) -> tuple[dict, list[str], list[str]]:
        mc._pytest(work / "dokimi", files, budget)  # imports the unmutated zz.py first, as the coverage pass does
        return {"dokimi/dokimi/zz.py": cover}, list(broken), list(skipped)

    monkeypatch.setattr(mc, "covering_tests", covering)
    out = tmp_path / "report.json"
    rc = mc.main(["--base", "HEAD~1", "--budget", "100", "--mutant-timeout", "30", "--json", str(out), *flags])
    return rc, json.loads(out.read_text(encoding="utf-8"))
