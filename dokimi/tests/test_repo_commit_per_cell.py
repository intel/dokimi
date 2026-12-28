# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``repo run --commit-per-cell``: a cell's commits take a date from its name, and nothing else differs
(contract §3, --commit-per-cell). No docker, no LLM."""

from __future__ import annotations

import json

import pytest

from dokimi.repos import RepoSource, load_manifest, open_source
from dokimi.repos.batch_ledger import cell_name
from dokimi.repos.commit_identity import cell_date
from dokimi.repos.workspace import Task, export_eval_dir, load_tasks, prepare_workspace, source_git_dir
from repo_eval_fixture import FakeRunner, cli_parser, fake_harness, git, make_repo

_RAW_R1 = "fix_add__guidance-raw__m-1__r1"


@pytest.fixture
def toy(tmp_path):
    root, base = make_repo(tmp_path)
    source = RepoSource.parse(f"{root}@HEAD")
    tree = open_source(source)
    manifest = load_manifest(tree, ".agent-eval/repo-eval.yaml")
    content = export_eval_dir(tree, manifest, tmp_path / "content")
    return {"root": root, "base": base, "manifest": manifest, "content": content,
            "tasks": {t.id: t for t in load_tasks(content, manifest)},
            "git_dir": source_git_dir(source, tree), "tmp": tmp_path}


def _prepare(toy, run_dir, task="fix_add", arm="guidance:raw", **kwargs):
    meta = prepare_workspace(toy["git_dir"], toy["manifest"], toy["tasks"][task], arm, toy["tmp"] / run_dir,
                             content_dir=toy["content"], **kwargs)
    return meta, toy["tmp"] / run_dir / "workspace"


def _commit_times(ws):
    """``(author, committer)`` unix time of every commit of the workspace, newest first."""
    return [tuple(int(t) for t in line.split()) for line in git(ws, "log", "--format=%at %ct").splitlines()]


def _stamp(date):
    from datetime import datetime

    return int(datetime.fromisoformat(date).timestamp())


def test_the_option_changes_the_commit_and_nothing_else(toy):
    plain, plain_ws = _prepare(toy, f"off/{_RAW_R1}")
    own, ws = _prepare(toy, f"on/{_RAW_R1}", commit_per_cell=True)
    assert own["start_sha"] != plain["start_sha"] and own["start_sha"] == git(ws, "rev-parse", "HEAD")
    assert git(ws, "rev-parse", "HEAD^{tree}") == git(plain_ws, "rev-parse", "HEAD^{tree}")
    assert git(ws, "log", "--format=%an|%ae|%cn|%ce|%B") == git(plain_ws, "log", "--format=%an|%ae|%cn|%ce|%B")
    assert git(ws, "status", "--short") == ""
    assert own["commit_per_cell"] is True and "commit_per_cell" not in plain
    assert {k: v for k, v in own.items() if k not in ("start_sha", "commit_per_cell")} == {
        k: v for k, v in plain.items() if k != "start_sha"}


def test_without_the_option_the_commit_is_the_one_of_before(toy):
    """A literal hash, of files written as bytes so that every host commits the same ones."""
    root = toy["tmp"] / "pin"
    root.mkdir()
    (root / "a.txt").write_bytes(b"one\n")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "code")
    task = Task("pin", {"id": "pin", "base": git(root, "rev-parse", "HEAD")}, toy["tmp"])
    meta = prepare_workspace(root / ".git", toy["manifest"], task, "guidance:raw", toy["tmp"] / "pin__r1")
    assert meta["start_sha"] == "20e13c2c19e8781aae48b1dc83104fb2683a26c9"  # gitleaks:allow


@pytest.mark.parametrize("name, date", [
    (cell_name("fix_add", "guidance:raw", "m-1", 1), "2000-04-27T11:27:39+00:00"),
    (cell_name("fix_add", "guidance:raw", "m-1", 2), "2000-02-27T21:21:10+00:00"),
    (cell_name("fix_add", "guidance:none", "m-1", 1), "2000-12-02T19:55:21+00:00"),
    (cell_name("fix_add", "guidance:raw", "m-2", 1), "2000-12-06T17:00:31+00:00"),
    (cell_name("fix:add+x@y", "patch:a.diff@0123456789ab", "m-1", 1), "2000-04-01T14:37:34+00:00"),
    (cell_name("fix_add", "guidance:none+skill:lint", "m-1", 1), "2000-06-15T16:17:16+00:00"),
    ("t\u00e2che__guidance-raw__m-1__r1", "2000-01-09T09:58:16+00:00"),
    ("t\udcff__guidance-raw__m-1__r1", "2000-12-15T15:55:31+00:00"),  # a task directory whose name is not UTF-8
])
def test_the_date_is_taken_from_the_cells_name(name, date):
    assert cell_date(name) == date


def test_a_cell_prepared_again_has_its_commit_and_the_next_repetition_another(toy):
    first, ws = _prepare(toy, f"b1/{_RAW_R1}", commit_per_cell=True)
    assert _commit_times(ws) == [(_stamp(cell_date(_RAW_R1)),) * 2]
    again, _ = _prepare(toy, f"b2/{_RAW_R1}", commit_per_cell=True)  # another batch: the name is the same
    second, _ = _prepare(toy, "b1/fix_add__guidance-raw__m-1__r2", commit_per_cell=True)
    assert again["start_sha"] == first["start_sha"] != second["start_sha"]


@pytest.mark.parametrize("task, arm, commits", [
    ("fix_add", "guidance:raw", 1),  # a setup patch, amended into the snapshot
    ("review_add", "guidance:raw", 2),  # the review commit, under another author, and the snapshot
    ("fix_add", "guidance:rev:HEAD", 1),
    ("review_add", "guidance:none+skill:{skill}", 2),
])
def test_every_commit_of_a_cell_takes_its_date(toy, task, arm, commits):
    skill = toy["tmp"] / "lint"
    skill.mkdir()
    (skill / "SKILL.md").write_text("---\nname: lint\ndescription: lint\n---\nLint.\n", encoding="utf-8")
    _, ws = _prepare(toy, "cell-a", task, arm.format(skill=skill), commit_per_cell=True)
    assert _commit_times(ws) == [(_stamp(cell_date("cell-a")),) * 2] * commits


def test_a_suite_task_whose_base_is_another_repository_takes_the_date_too(toy):
    other = toy["tmp"] / "other"
    other.mkdir()
    (other / "lib.py").write_text("x = 1\n", encoding="utf-8")
    git(other, "init", "-q")
    git(other, "add", "-A")
    git(other, "commit", "-qm", "code")
    base = git(other, "rev-parse", "HEAD")
    task = Task("suite", {"id": "suite", "base": base}, toy["tmp"])
    prepare_workspace(toy["git_dir"], toy["manifest"], task, "guidance:raw", toy["tmp"] / "cell-s",
                      base_git_dir=other / ".git", commit_per_cell=True)
    assert _commit_times(toy["tmp"] / "cell-s" / "workspace") == [(_stamp(cell_date("cell-s")),) * 2]


@pytest.mark.parametrize("own", [False, True])
def test_a_date_the_host_sets_changes_no_commit(toy, monkeypatch, own):
    expected, _ = _prepare(toy, "a/cell", "review_add", commit_per_cell=own)
    monkeypatch.setenv("GIT_AUTHOR_DATE", "2030-05-05T05:05:05+00:00")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2031-06-06T06:06:06+00:00")
    meta, _ = _prepare(toy, "b/cell", "review_add", commit_per_cell=own)
    assert meta["start_sha"] == expected["start_sha"]


@pytest.fixture
def batch(tmp_path, monkeypatch):
    root, _ = make_repo(tmp_path)
    exe, profile = fake_harness(tmp_path)
    runner = FakeRunner()
    monkeypatch.setattr("dokimi.repos.container.DockerRunner", lambda *a, **k: runner)
    monkeypatch.setenv("FAKE_ACTION", "fix")
    return {"argv": ["repo", "run", f"{root}@HEAD", "--manifest", ".agent-eval/repo-eval.yaml", "--harness",
                     str(profile), "--bin", str(exe), "--model", "m-1", "--name", "b1", "--out", str(tmp_path / "runs"),
                     "--cache-root", str(tmp_path / "caches"), "--agent-network", "host", "--task", "fix_add",
                     "--arm", "guidance:raw"],
            "dir": tmp_path / "runs" / "b1", "runner": runner}


def _run(batch, *extra):
    args = cli_parser().parse_args([*batch["argv"], *extra])
    args.func(args)


def _meta(batch, rep=1):
    return json.loads((batch["dir"] / f"fix_add__guidance-raw__m-1__r{rep}" / "meta.json").read_text(encoding="utf-8"))


def _refused(batch, capsys, *extra):
    """stderr of a resume that is refused before any agent starts."""
    batch["runner"].specs.clear()
    capsys.readouterr()
    with pytest.raises(SystemExit) as stop:
        _run(batch, "--reps", "2", *extra)
    assert stop.value.code == 1
    assert not [s for s in batch["runner"].specs if "-p" in s.argv]
    return capsys.readouterr().err


def test_a_batch_records_the_option_and_gives_each_cell_its_commit(batch):
    _run(batch, "--reps", "2", "--commit-per-cell")
    first, second = _meta(batch, 1), _meta(batch, 2)
    assert first["commit_per_cell"] is True and first["start_sha"] != second["start_sha"]


def test_a_batch_without_the_option_records_no_key_and_one_commit(batch):
    _run(batch, "--reps", "2")
    assert "commit_per_cell" not in _meta(batch, 1)
    assert _meta(batch, 1)["start_sha"] == _meta(batch, 2)["start_sha"]


@pytest.mark.parametrize("started, resumed", [(["--commit-per-cell"], []), ([], ["--commit-per-cell"])])
def test_a_resume_with_the_other_setting_is_refused_and_says_why(batch, capsys, started, resumed):
    _run(batch, *started)
    err = _refused(batch, capsys, *resumed)
    assert "holds cells of another execution" in err
    assert "other --commit-per-cell setting (docs/repo-evaluation-contract.md §3, --commit-per-cell)" in err


@pytest.mark.parametrize("setting", [[], ["--commit-per-cell"]])
def test_a_batch_grows_with_the_same_setting(batch, capsys, setting):
    _run(batch, *setting)
    capsys.readouterr()
    _run(batch, "--reps", "2", *setting)
    assert "1 ran, 1 already done" in capsys.readouterr().out


@pytest.mark.parametrize("setting", [[], ["--commit-per-cell"]])
def test_a_refusal_for_another_reason_does_not_name_the_option(batch, capsys, setting):
    _run(batch, *setting)
    err = _refused(batch, capsys, "--tools", "read", *setting)
    assert "holds cells of another execution" in err and "commit-per-cell" not in err


@pytest.mark.parametrize("text", [None, b"{", b"\xff", b"[]", b'{"commit_per_cell": "yes"}', b"[" * 100_000])
def test_a_meta_json_that_does_not_tell_the_setting_adds_nothing(batch, capsys, text):
    _run(batch)
    path = batch["dir"] / _RAW_R1 / "meta.json"
    if text is None:
        path.unlink()
    else:
        path.write_bytes(text)
    err = _refused(batch, capsys, "--commit-per-cell")
    assert "holds cells of another execution" in err and "setting" not in err
