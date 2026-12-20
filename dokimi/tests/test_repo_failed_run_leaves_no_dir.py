# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2056: a ``repo run`` refused for a manifest without ``image``, and an ``eval check`` that fails at the docker
image check, leave no work directory behind. A directory that existed before the run, and what is in it, stays."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

from dokimi.repos.container import DockerError
from repo_eval_fixture import MANIFEST, FakeRunner, cli_parser, fake_harness, make_repo


class _NoDocker(FakeRunner):
    def image_exists(self, tag: str) -> bool:
        raise DockerError(f"docker image inspect {tag}: cannot run 'docker': [Errno 2] No such file or directory")


def _write_manifest(root: Path, name: str, drop: tuple[str, ...]) -> None:
    manifest = copy.deepcopy(MANIFEST)
    for key in drop:
        manifest.pop(key)
    if "source" in drop:  # a manifest with no clone URL cannot name {source_dir} in an entry point
        manifest["entry_points"] = {"grade": manifest["entry_points"]["grade"]}
    (root / name).write_text(json.dumps(manifest), encoding="utf-8")


def _call(argv: list[str], monkeypatch, runner) -> None:
    monkeypatch.setattr("dokimi.repos.container.DockerRunner", lambda *a, **k: runner)
    args = cli_parser().parse_args(argv)
    args.func(args)


def _run_argv(tmp_path: Path, root: Path, manifest: str) -> list[str]:
    _, profile = fake_harness(tmp_path)
    return ["repo", "run", str(root), "--manifest", manifest, "--arm", "guidance:none", "--model", "x", "--name", "name",
            "--harness", str(profile), "--bin", "python", "--out-dir", str(tmp_path / "runs"),
            "--cache-root", str(tmp_path / "runs-caches")]


def _check_argv(tmp_path: Path, root: Path, manifest: str, out: Path) -> list[str]:
    return ["eval", "check", str(root), "--manifest", manifest, "--out-dir", str(out),
            "--cache-root", str(tmp_path / "check-caches")]


def test_a_manifest_without_image_is_refused_before_the_batch_lock_is_taken(tmp_path, monkeypatch, capsys):
    root, _ = make_repo(tmp_path)
    _write_manifest(root, "m.json", ("image",))
    with pytest.raises(SystemExit) as exc:
        _call(_run_argv(tmp_path, root, "m.json"), monkeypatch, FakeRunner())
    assert exc.value.code == 1  # the exit code is unchanged
    assert "m.json declares no `image`; entry points and agents run in it" in capsys.readouterr().err
    assert not (tmp_path / "runs" / "name").exists()  # no `name/_eval/lock`


def test_a_refused_manifest_without_image_leaves_a_batch_that_was_already_there(tmp_path, monkeypatch, capsys):
    root, _ = make_repo(tmp_path)
    _write_manifest(root, "m.json", ("image",))
    held = tmp_path / "runs" / "name" / "_eval"
    held.mkdir(parents=True)
    (held / "batch.json").write_text("{}\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        _call(_run_argv(tmp_path, root, "m.json"), monkeypatch, FakeRunner())
    capsys.readouterr()
    assert sorted(p.name for p in held.iterdir()) == ["batch.json"]


@pytest.mark.parametrize("drop", [(), ("source",)], ids=["good manifest", "no source"])
def test_a_failed_docker_image_check_leaves_no_out_dir(tmp_path, monkeypatch, capsys, drop):
    root, _ = make_repo(tmp_path)
    _write_manifest(root, "m.json", drop)
    out = tmp_path / "repo-check"
    with pytest.raises(SystemExit) as exc:
        _call(_check_argv(tmp_path, root, "m.json", out), monkeypatch, _NoDocker())
    assert exc.value.code == 1  # the exit code is unchanged
    assert "docker image inspect dokimi/toy:worktree-" in capsys.readouterr().err
    assert not out.exists()  # no `_eval/build-context`, no `_eval/content`


def test_a_failed_docker_image_check_keeps_what_an_existing_out_dir_held(tmp_path, monkeypatch, capsys):
    root, _ = make_repo(tmp_path)
    _write_manifest(root, "m.json", ("source",))
    out = tmp_path / "work"
    (out / "check").mkdir(parents=True)
    (out / "check" / "check.json").write_text('{"tasks": []}\n', encoding="utf-8")
    (out / "notes.txt").write_text("mine\n", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        _call(_check_argv(tmp_path, root, "m.json", out), monkeypatch, _NoDocker())
    capsys.readouterr()
    assert exc.value.code == 1
    assert sorted(p.name for p in out.iterdir()) == ["check", "notes.txt"]  # `_eval` was this run's: gone
    assert (out / "check" / "check.json").read_text(encoding="utf-8") == '{"tasks": []}\n'
    assert (out / "notes.txt").read_text(encoding="utf-8") == "mine\n"


def test_an_existing_empty_out_dir_stays_after_a_failed_docker_image_check(tmp_path, monkeypatch, capsys):
    root, _ = make_repo(tmp_path)
    _write_manifest(root, "m.json", ("source",))
    out = tmp_path / "work"
    out.mkdir()
    with pytest.raises(SystemExit):
        _call(_check_argv(tmp_path, root, "m.json", out), monkeypatch, _NoDocker())
    capsys.readouterr()
    assert out.is_dir() and not list(out.iterdir())


def test_a_check_whose_out_dir_cannot_be_listed_removes_nothing(tmp_path, monkeypatch, capsys):
    root, _ = make_repo(tmp_path)
    _write_manifest(root, "m.json", ("source",))
    out = (tmp_path / "work").resolve()
    (out / "_eval").mkdir(parents=True)
    (out / "_eval" / "mine.txt").write_text("mine\n", encoding="utf-8")
    real_listdir = os.listdir

    def listdir(path="."):
        if Path(path) == out:  # what `out` held is unknown
            raise PermissionError(13, "Permission denied", str(path))
        return real_listdir(path)

    monkeypatch.setattr(os, "listdir", listdir)
    with pytest.raises(SystemExit) as exc:
        _call(_check_argv(tmp_path, root, "m.json", out), monkeypatch, _NoDocker())
    capsys.readouterr()
    assert exc.value.code == 1
    assert (out / "_eval" / "mine.txt").read_text(encoding="utf-8") == "mine\n"


def test_a_check_of_an_unknown_task_leaves_no_out_dir(tmp_path, monkeypatch, capsys):
    root, _ = make_repo(tmp_path)
    out = tmp_path / "chk"
    with pytest.raises(SystemExit) as exc:
        _call(_check_argv(tmp_path, root, ".agent-eval/repo-eval.yaml", out) + ["--task", "nope"], monkeypatch,
              FakeRunner())
    assert exc.value.code == 1
    assert "no such task(s) under .agent-eval/tasks: nope" in capsys.readouterr().err
    assert not out.exists()  # the eval tree was exported before the task was looked up


def test_a_check_with_arms_names_them_and_keeps_its_report(tmp_path, monkeypatch, capsys):
    root, _ = make_repo(tmp_path)
    out = tmp_path / "chk"
    _call(_check_argv(tmp_path, root, ".agent-eval/repo-eval.yaml", out) + ["--arm", "guidance:none"], monkeypatch,
          FakeRunner())
    assert "1 arm(s) ok: guidance:none" in capsys.readouterr().err
    assert (out / "check" / "check.json").is_file()


def test_a_check_that_finds_a_broken_task_keeps_its_report(tmp_path, monkeypatch, capsys):
    root, _ = make_repo(tmp_path)
    grader = root / ".agent-eval" / "grade.py"
    grader.write_text(grader.read_text(encoding="utf-8").replace("ok = mod.add(2, 3) == 5", "ok = True"),
                      encoding="utf-8")
    out = tmp_path / "chk"
    with pytest.raises(SystemExit) as exc:
        _call(_check_argv(tmp_path, root, ".agent-eval/repo-eval.yaml", out), monkeypatch, FakeRunner())
    capsys.readouterr()
    assert exc.value.code == 1
    assert (out / "check" / "check.json").is_file()  # a verdict is a result, not a failed run
