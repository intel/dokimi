# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""What a cell's directory says happened (#687): a ``--force`` rerun keeps the finished cell until its own
``result.json`` lands. No docker, no LLM."""

from __future__ import annotations

import json
import shutil

import pytest

from dokimi.repos.container import ContainerError
from dokimi.repos.workspace import PrepError
from repo_eval_fixture import FakeRunner, cli_parser, fake_harness, make_repo
from unlistable_dir import unlistable

CELL = "fix_add__guidance-raw__m-1__r1"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root, _ = make_repo(tmp_path)
    exe, profile = fake_harness(tmp_path)
    runner = FakeRunner()
    monkeypatch.setattr("dokimi.repos.container.DockerRunner", lambda *a, **k: runner)
    monkeypatch.setenv("FAKE_ACTION", "break")  # the first run's cell fails: a pass after it is the rerun's
    return {"root": root, "exe": exe, "profile": profile, "runner": runner, "out": tmp_path / "runs"}


def _run(s, *extra) -> int:
    argv = ["repo", "run", f"{s['root']}@HEAD", "--manifest", ".agent-eval/repo-eval.yaml", "--harness",
            str(s["profile"]), "--bin", str(s["exe"]), "--model", "m-1", "--name", "b1", "--out", str(s["out"]),
            "--cache-root", str(s["out"] / "caches"), "--agent-network", "host", "--arm", "guidance:raw",
            "--task", "fix_add", *extra]
    args = cli_parser().parse_args(argv)
    try:
        args.func(args)
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def _cell(s):
    return s["out"] / "b1" / CELL


def _agent_runs(s) -> int:
    return len([spec for spec in s["runner"].specs if "-p" in spec.argv])


def _fail_the_agent_container(s, monkeypatch):
    fake = s["runner"].run

    def run(spec, **kwargs):
        if "-p" in spec.argv:
            raise ContainerError("docker: the agent container could not start")
        return fake(spec, **kwargs)

    monkeypatch.setattr(s["runner"], "run", run)


def _fail_the_workspace(s, monkeypatch):
    def prepare(*args, **kwargs):
        raise PrepError("task fix_add: base revision is gone")

    monkeypatch.setattr("dokimi.repos.runner.prepare_workspace", prepare)


@pytest.mark.parametrize(("break_it", "code"), [
    (lambda s, mp: mp.setenv("FAKE_ACTION", "silent"), 5),  # the harness exits 1 before its first trace line
    (_fail_the_agent_container, 1),
    (_fail_the_workspace, 1),
], ids=["crash-before-trace", "agent-container-error", "workspace-error"])
def test_a_forced_rerun_that_writes_no_result_leaves_the_finished_cell_in_place(setup, monkeypatch, capsys,
                                                                                 break_it, code):
    assert _run(setup) == 0
    before = {p.name: p.read_bytes() for p in _cell(setup).iterdir() if p.is_file()}
    assert "result.json" in before
    capsys.readouterr()
    with monkeypatch.context() as mp:
        break_it(setup, mp)
        assert _run(setup, "--force") == code
    assert "0 ran, 0 already done, 1 crashed" in capsys.readouterr().out
    assert {p.name: p.read_bytes() for p in _cell(setup).iterdir() if p.is_file()} == before
    assert not list((setup["out"] / "b1" / "_eval").glob(f"*/{CELL}"))  # no copy of it left behind
    setup["runner"].specs.clear()
    assert _run(setup) == 0 and _agent_runs(setup) == 0  # kept: the next run reuses it


@pytest.mark.parametrize("before", ["finished", "unfinished", "never run"])
def test_a_forced_run_that_lands_writes_the_cells_new_result(setup, monkeypatch, before):
    if before != "never run":
        assert _run(setup) == 0
        assert json.loads((_cell(setup) / "result.json").read_text(encoding="utf-8"))["grade"]["success"] is False
    if before == "unfinished":  # a cell an earlier run started and never finished: nothing to keep
        (_cell(setup) / "result.json").unlink()
    monkeypatch.setenv("FAKE_ACTION", "fix")
    assert _run(setup, "--force") == 0
    assert json.loads((_cell(setup) / "result.json").read_text(encoding="utf-8"))["grade"]["success"] is True
    assert not list((setup["out"] / "b1" / "_eval").glob(f"*/{CELL}"))  # the old cell is gone, not kept aside


@pytest.mark.parametrize(("killed", "success"), [("while the agent ran", False), ("after the result landed", True)])
def test_a_forced_rerun_killed_part_way_is_settled_by_the_next_run(setup, monkeypatch, tmp_path, killed, success):
    """A SIGKILL runs no cleanup: the batch dir is left as it was at that moment. The next run, without --force,
    keeps the old result when the rerun wrote none, and the rerun's when it did."""
    assert _run(setup) == 0
    old = (_cell(setup) / "result.json").read_bytes()
    batch, snapshot = setup["out"] / "b1", tmp_path / "at-the-kill"
    fake = setup["runner"].run

    def run(spec, **kwargs):  # the batch dir as the agent starts: the old cell is put aside, the new one is unfinished
        if "-p" in spec.argv:
            shutil.copytree(batch, snapshot, symlinks=True)
        return fake(spec, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(setup["runner"], "run", run)
        mp.setenv("FAKE_ACTION", "fix")
        assert _run(setup, "--force") == 0
    if killed == "after the result landed":  # the old copy is still aside, the new result.json is written
        for aside in snapshot.glob(f"_eval/*/{CELL}"):
            shutil.copytree(aside, batch / aside.relative_to(snapshot), symlinks=True)
    else:
        shutil.rmtree(batch)
        shutil.copytree(snapshot, batch, symlinks=True)
    assert not (_cell(setup) / "result.json").exists() or success  # the state a kill leaves
    setup["runner"].specs.clear()
    assert _run(setup) == 0 and _agent_runs(setup) == 0
    result = (_cell(setup) / "result.json").read_bytes()
    assert (result == old) is not success
    assert json.loads(result)["grade"]["success"] is success
    assert not list(batch.glob(f"_eval/*/{CELL}"))


def test_what_is_not_a_cell_in_the_replaced_dir_is_left_where_it_is(setup):
    assert _run(setup) == 0
    replaced = setup["out"] / "b1" / "_eval" / "replaced"
    replaced.mkdir()
    (replaced / "notes.txt").write_text("not a cell", encoding="utf-8")
    (replaced / "linked").symlink_to(_cell(setup), target_is_directory=True)
    setup["runner"].specs.clear()
    assert _run(setup) == 0 and _agent_runs(setup) == 0
    assert sorted(p.name for p in replaced.iterdir()) == ["linked", "notes.txt"]
    assert not (setup["out"] / "b1" / "notes.txt").exists() and (_cell(setup) / "result.json").is_file()


def test_a_replaced_dir_that_cannot_be_listed_refuses_the_run_before_any_cell(setup, capsys):
    """Its cells cannot be told from none: as with an unlistable batch dir (contract §9), the run is refused."""
    assert _run(setup) == 0
    replaced = setup["out"] / "b1" / "_eval" / "replaced"
    replaced.mkdir()
    capsys.readouterr()
    setup["runner"].specs.clear()
    with unlistable(replaced):
        assert _run(setup, "--force") == 1
    err = capsys.readouterr().err
    assert f"cannot list {replaced}: Permission denied; the cells a --force run put aside there" in err
    assert _agent_runs(setup) == 0 and (_cell(setup) / "result.json").is_file()
