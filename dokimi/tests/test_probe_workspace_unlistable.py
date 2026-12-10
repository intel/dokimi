# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A probe workspace the agent left an unlistable or read-only entry in is removed: repo reach (the probe base and
the shadow directory) and skill-reach (the probe base). A real ``chmod`` tree; no LLM."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
import yaml

from dokimi.harnesses.agent_sandbox import _can_unlock
from dokimi.repos import WorkTree, load_manifest
from dokimi.repos.harness_profile import load_profile
from dokimi.repos.reach import SeededFile, _shadowed, run_reach
from dokimi.repos.skill_reach import load_catalogue, run_skill_reach

pytestmark = pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0 or sys.platform == "win32",
                                reason="a directory at mode 0 is listable by root, and by Windows")

#: Each case: what the agent leaves in its working directory (and where the shadow file's directory is).
_UNLOCK = pytest.mark.skipif(not _can_unlock(), reason="the repair needs O_NOFOLLOW, O_DIRECTORY and /proc/self/fd")
MODES = [pytest.param(0o000, id="0o000", marks=_UNLOCK), pytest.param(0o111, id="0o111", marks=_UNLOCK),
         pytest.param(0o555, id="0o555", marks=_UNLOCK), pytest.param("readonly-file", id="readonly-file")]

#: Answers NONE after leaving ``locked/deep/f`` (the two directories at the mode in FAKE_LOCK) in its cwd and,
#: when FAKE_LOCK is ``readonly-file``, ``locked/f`` at 0o444 in a writable directory.
FAKE_HARNESS = r'''
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("1.2.3 (Fake)"); sys.exit(0)
cwd = Path.cwd()
lock = os.environ["FAKE_LOCK"]
if not (cwd / "locked").exists():
    if lock == "readonly-file":
        (cwd / "locked" / "deep").mkdir(parents=True)
        (cwd / "locked" / "deep" / "f").write_text("x")
        os.chmod(cwd / "locked" / "deep" / "f", 0o444)
    else:
        (cwd / "locked" / "deep").mkdir(parents=True)
        (cwd / "locked" / "deep" / "f").write_text("x")
        os.chmod(cwd / "locked" / "deep", int(lock, 8))
        os.chmod(cwd / "locked", int(lock, 8))
print(json.dumps({"type": "system", "subtype": "init", "claude_code_version": "1.2.3"}))
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "NONE",
                  "total_cost_usd": 0.001, "num_turns": 1, "usage": {}, "permission_denials": []}))
'''


def _profile(tmp_path: Path):
    script = tmp_path / "fake_harness.py"
    script.write_text(FAKE_HARNESS, encoding="utf-8")
    raw = {
        "schema": "harness_profile.v1", "name": "fake", "bin": sys.executable,
        "version_cmd": ["{bin}", str(script), "--version"],
        "invoke": ["{bin}", str(script), "-p", "{prompt}", "--model", "{model}", "--max-budget-usd", "{budget}",
                   "{tools}"],
        "tools": {"none": ["--tools", ""], "read": ["--tools", "Read"], "skills": ["--tools", "Skill"]},
        "config_dir_env": "FAKE_CONFIG_DIR",
        "env_allow": ["PATH", "FAKE_LOCK", "LD_LIBRARY_PATH", "SYSTEMROOT"],
        "trace": "claude-stream-json",
        "guidance": {"names": ["CLAUDE.md"]},
        "skills": {"project_dirs": [".fake/skills"], "user_dirs": ["config:skills"]},
    }
    path = tmp_path / "fake.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return load_profile(path)


def _mode_text(mode: int | str) -> str:
    return mode if isinstance(mode, str) else format(mode, "o")


@pytest.mark.parametrize("mode", MODES)
def test_reach_removes_a_probe_base_the_agent_left_unlistable(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("FAKE_LOCK", _mode_text(mode))
    root = tmp_path / "repo"
    (root / "evals" / "tasks").mkdir(parents=True)
    (root / "CLAUDE.md").write_text("# root claude\n", encoding="utf-8")
    (root / "evals" / "tasks" / ".keep").write_text("", encoding="utf-8")
    (root / "evals" / "repo-eval.yaml").write_text(yaml.safe_dump({
        "schema": "repo_manifest.v1", "id": "toy", "eval_dir": "evals", "guidance": {"globs": ["CLAUDE.md"]},
        "entry_points": {"grade": "python3 evals/grade.py {run_dir}"}, "tasks": "evals/tasks",
    }), encoding="utf-8")
    tree = WorkTree(root)
    work = tmp_path / "work"
    work.mkdir()
    payload = run_reach(tree=tree, manifest=load_manifest(tree, "evals/repo-eval.yaml"),
                        profile=_profile(tmp_path), model="m", out_dir=tmp_path / "out", work_dir=work, salt="s",
                        only=("cwd=.",))
    assert payload["records"]  # the scenarios ran to the end
    assert list(work.iterdir()) == []


@pytest.mark.parametrize("mode", MODES)
def test_skill_reach_removes_a_probe_base_the_agent_left_unlistable(tmp_path, monkeypatch, mode):
    from dokimi.repos import skill_reach
    monkeypatch.setenv("FAKE_LOCK", _mode_text(mode))
    monkeypatch.setattr(skill_reach, "check_skill_ancestors", lambda *a, **k: None)
    cases = [c for c in load_catalogue() if c.id == "project-client"]
    work = tmp_path / "work"
    work.mkdir()
    payload = run_skill_reach(profile=_profile(tmp_path), model="m", out_dir=tmp_path / "out", cases=cases,
                              work_dir=work, salt="s", timeout_s=60)
    assert payload["records"]
    assert list(work.iterdir()) == []


@pytest.mark.parametrize("mode", MODES)
def test_reach_removes_the_shadow_directory_the_agent_left_unlistable(tmp_path, mode):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    item = SeededFile("shadowdir/inner/CLAUDE.md", "h", "t")
    with _shadowed(workspace, item):
        other = workspace / "shadowdir" / "other" / "deep"  # the agent's own directories, beside the shadow file's
        other.mkdir(parents=True)
        (other / "f").write_text("x", encoding="utf-8")
        if mode == "readonly-file":
            os.chmod(other / "f", 0o444)
        else:
            os.chmod(other, mode)
            os.chmod(other.parent, mode)
    assert not (workspace / "shadowdir").exists()
    assert list(workspace.iterdir()) == []
