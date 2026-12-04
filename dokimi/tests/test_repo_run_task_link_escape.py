# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""repo run must refuse task.json symlinks that leave the source repository."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

MANIFEST = """schema: repo_manifest.v1
id: toy
source: {url: "https://example.invalid/toy"}
eval_dir: .agent-eval
guidance: {globs: ["**/AGENTS.md"]}
image: {dockerfile: .agent-eval/Dockerfile, network: none}
entry_points: {grade: "python3 {eval_dir}/grade.py grade {run_dir}"}
tasks: .agent-eval/tasks
"""


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=a@b", "-c", "user.name=n", *args],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


@pytest.mark.parametrize(
    ("suffix", "link_kind"),
    [("", "file"), ("@HEAD", "file"), ("", "directory"), ("", "directory_with_external_file")],
)
def test_run_refuses_task_link_leaving_repo(tmp_path: Path, suffix: str, link_kind: str) -> None:
    repo = tmp_path / "fx"
    task_dir = repo / ".agent-eval" / "tasks" / "t1"
    task_dir.mkdir(parents=True)
    (repo / "AGENTS.md").write_text("hi\n", encoding="utf-8")
    (repo / ".agent-eval" / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (repo / ".agent-eval" / "grade.py").write_text("x\n", encoding="utf-8")
    (repo / ".agent-eval" / "repo-eval.yaml").write_text(MANIFEST, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    outside_task = tmp_path / "outside" / "t1"
    outside_task.mkdir(parents=True)
    (outside_task / "task.json").write_text(
        '{"id":"t1","base":"%s","instruction":"x","grader":"g"}' % base,
        encoding="utf-8",
    )
    if link_kind == "file":
        (task_dir / "task.json").symlink_to(outside_task / "task.json")
    elif link_kind == "directory":
        task_dir.rmdir()
        task_dir.symlink_to(outside_task, target_is_directory=True)
    else:
        shared = repo / ".agent-eval" / "shared"
        shared.mkdir()
        (shared / "task.json").symlink_to(outside_task / "task.json")
        task_dir.rmdir()
        task_dir.symlink_to(shared, target_is_directory=True)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "link")

    docker = tmp_path / "fakedocker"
    docker.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    docker.chmod(0o755)
    batch = tmp_path / "b"
    run = subprocess.run(
        [
            sys.executable, str(ROOT / "cli.py"), "repo", "run", str(repo) + suffix,
            "--manifest", ".agent-eval/repo-eval.yaml", "--arm", "guidance:none",
            "--model", "m", "--name", "run", "--out-dir", str(batch),
            "--image", "nonexist", "--bin", "/bin/true", "--docker", str(docker),
        ],
        capture_output=True, text=True, cwd=ROOT,
    )
    out = run.stdout + run.stderr
    assert "path escapes the repository" in out, out
    assert run.returncode == 2, out
    assert not (batch / "run" / "_eval" / "content" / "tasks" / "t1" / "task.json").exists()

def test_run_refuses_task_link_that_escapes_after_eval_dir_relocation(tmp_path: Path) -> None:
    repo = tmp_path / "fx"
    task_dir = repo / "a" / "b" / "c" / "d" / "tasks" / "t1"
    task_dir.mkdir(parents=True)
    (repo / "AGENTS.md").write_text("hi\\n", encoding="utf-8")
    eval_dir = repo / "a" / "b" / "c" / "d"
    (eval_dir / "Dockerfile").write_text("FROM scratch\\n", encoding="utf-8")
    (eval_dir / "grade.py").write_text("x\\n", encoding="utf-8")
    manifest = repo / "repo-eval.yaml"
    manifest.write_text(
        MANIFEST.replace("eval_dir: .agent-eval", "eval_dir: a/b/c/d")
        .replace("tasks: .agent-eval/tasks", "tasks: a/b/c/d/tasks")
        .replace("dockerfile: .agent-eval/Dockerfile", "dockerfile: a/b/c/d/Dockerfile"),
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    outside_data = '{"id":"t1","base":"%s","instruction":"x","grader":"g"}' % base
    (repo / "outside.json").write_text(outside_data, encoding="utf-8")
    # After export, the same relative link resolves here, outside the staged eval directory.
    (tmp_path / "outside.json").write_text(outside_data, encoding="utf-8")
    (task_dir / "task.json").symlink_to("../../../../../../outside.json")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "relocated task link")

    docker = tmp_path / "fakedocker"
    docker.write_text("#!/bin/sh\\nexit 0\\n", encoding="utf-8")
    docker.chmod(0o755)
    batch = tmp_path / "b"
    run = subprocess.run(
        [
            sys.executable, str(ROOT / "cli.py"), "repo", "run", str(repo),
            "--manifest", "repo-eval.yaml", "--arm", "guidance:none",
            "--model", "m", "--name", "run", "--out-dir", str(batch),
            "--image", "nonexist", "--bin", "/bin/true", "--docker", str(docker),
        ],
        capture_output=True, text=True, cwd=ROOT,
    )
    out = run.stdout + run.stderr
    assert "path escapes the repository" in out, out
    assert run.returncode == 2, out
\n