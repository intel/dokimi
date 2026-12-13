# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""What a cell's directory and a self-check verdict say happened (#687): a ``--force`` rerun keeps the finished cell
until its own ``result.json`` lands, and a flaky oracle is not reported unsupported. No docker, no LLM."""

from __future__ import annotations

import json
import os
import shutil
import stat
from types import SimpleNamespace

import pytest

from dokimi.repos import selfcheck
from dokimi.repos.cell_replace import remove_tree
from dokimi.repos.container import ContainerError
from dokimi.repos.workspace import PrepError, Task
from repo_eval_fixture import FakeRunner, cli_parser, fake_harness, make_repo
from unlistable_dir import unlistable

CELL = "fix_add__guidance-raw__m-1__r1"
posix_only = pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                                reason="needs POSIX permissions and a non-root user")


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
    out = capsys.readouterr().out
    assert "0 ran, 0 already done, 1 crashed" in out
    unfinished = setup["out"] / "b1" / "_eval" / "unfinished" / CELL
    assert f"{CELL}: the rerun wrote no result.json, so the cell keeps its earlier result; the rerun's files are in " \
           f"{unfinished}" in out
    assert {p.name: p.read_bytes() for p in _cell(setup).iterdir() if p.is_file()} == before
    assert not (setup["out"] / "b1" / "_eval" / "replaced" / CELL).exists()  # no copy of it left behind
    if code == 5:  # what the crashed harness wrote is kept for the user
        assert (unfinished / "agent.stderr").is_file() and (unfinished / "meta.json").is_file()
    setup["runner"].specs.clear()
    assert _run(setup) == 0 and _agent_runs(setup) == 0  # kept: the next run reuses it


def test_a_second_crashed_forced_rerun_still_keeps_the_result(setup, monkeypatch):
    assert _run(setup) == 0
    old = (_cell(setup) / "result.json").read_bytes()
    monkeypatch.setenv("FAKE_ACTION", "silent")
    unfinished = setup["out"] / "b1" / "_eval" / "unfinished" / CELL
    for _ in range(2):
        assert _run(setup, "--force") == 5
        assert (_cell(setup) / "result.json").read_bytes() == old
    assert (unfinished / "agent.stderr").is_file()  # the second rerun's files replaced the first one's


def test_crashed_forced_reruns_of_two_cells_each_keep_their_result(setup, monkeypatch, capsys):
    """The second cell is put aside and put back after the first: ``_eval/replaced`` and ``_eval/unfinished``
    exist by then."""
    assert _run(setup, "--reps", "2") == 0
    cells = [_cell(setup).with_name(CELL[:-1] + rep) for rep in ("1", "2")]
    old = {rd.name: (rd / "result.json").read_bytes() for rd in cells}
    capsys.readouterr()
    monkeypatch.setenv("FAKE_ACTION", "silent")
    assert _run(setup, "--reps", "2", "--force") == 5
    out = capsys.readouterr().out
    assert "0 ran, 0 already done, 2 crashed" in out
    for rd in cells:
        assert (rd / "result.json").read_bytes() == old[rd.name]
        assert f"{rd.name}: the rerun wrote no result.json, so the cell keeps its earlier result" in out
        assert (setup["out"] / "b1" / "_eval" / "unfinished" / rd.name / "agent.stderr").is_file()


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
    assert not (batch / "_eval" / "replaced" / CELL).exists()


def test_a_crashed_forced_rerun_of_another_execution_leaves_the_cell_to_run_again(setup, monkeypatch, capsys, tmp_path):
    """The old result was of another harness binary: the next plain run would refuse it (contract §9), so the cell
    stays unfinished and runs on the next run, and the old cell stays out of the batch, named in the log."""
    assert _run(setup) == 0
    old = (_cell(setup) / "result.json").read_bytes()
    changed = tmp_path / "changed-agent"
    changed.write_bytes(setup["exe"].read_bytes() + b"\n# another build\n")
    changed.chmod(0o755)
    setup = {**setup, "exe": changed}
    capsys.readouterr()
    with monkeypatch.context() as mp:
        mp.setenv("FAKE_ACTION", "silent")
        assert _run(setup, "--force") == 5
    aside = setup["out"] / "b1" / "_eval" / "replaced" / CELL
    assert f"{CELL}: its earlier result, of another execution than this run's, stays in {aside}" in capsys.readouterr().out
    assert not (_cell(setup) / "result.json").exists() and (_cell(setup) / "agent.stderr").is_file()
    assert (aside / "result.json").read_bytes() == old
    setup["runner"].specs.clear()
    assert _run(setup) == 0 and _agent_runs(setup) == 1  # the plain run runs the cell, and nothing refuses the batch
    assert (_cell(setup) / "result.json").read_bytes() != old
    assert _run(setup) == 0 and not aside.exists()  # once the cell has its new result, the old one goes


def test_a_cell_put_aside_outside_this_runs_plan_stays_aside(setup, capsys):
    """This run gives it no execution to compare, even when nothing says how the old cell ran."""
    assert _run(setup) == 0
    aside = setup["out"] / "b1" / "_eval" / "replaced" / "fix_add__guidance-raw__m-1__r2"
    aside.mkdir(parents=True)
    (aside / "result.json").write_text("{}", encoding="utf-8")
    capsys.readouterr()
    assert _run(setup) == 0
    out = capsys.readouterr().out
    assert f"{aside.name}: not in this run's plan; its earlier result stays in {aside} until a run of the cell " \
           "settles it" in out and "of another execution" not in out
    assert (aside / "result.json").is_file() and not (setup["out"] / "b1" / aside.name).exists()


@pytest.mark.parametrize("kind", ["file", "symlink"])
def test_what_is_not_a_cell_in_the_replaced_dir_is_left_where_it_is(setup, tmp_path, kind):
    """Even under a cell's name: settling it would delete or move what is not a cell the run put aside."""
    assert _run(setup) == 0
    replaced = setup["out"] / "b1" / "_eval" / "replaced"
    replaced.mkdir()
    (replaced / "notes.txt").write_text("not a cell", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    shutil.copytree(_cell(setup), elsewhere)
    if kind == "file":
        (replaced / CELL).write_text("not a cell", encoding="utf-8")
    else:
        (replaced / CELL).symlink_to(elsewhere, target_is_directory=True)
    setup["runner"].specs.clear()
    assert _run(setup) == 0 and _agent_runs(setup) == 0
    assert sorted(p.name for p in replaced.iterdir()) == [CELL, "notes.txt"]
    assert (replaced / CELL).is_symlink() is (kind == "symlink") and (elsewhere / "result.json").is_file()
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


# ------------------------------------------------------------------ eval check: flaky before unsupported


@posix_only
def test_rmtree_clears_directories_an_agent_made_read_only(tmp_path):
    deep = tmp_path / "rd/workspace/.git/objects"
    deep.mkdir(parents=True)
    (deep / "x").write_text("x")
    outside = tmp_path / "cache"
    outside.mkdir()
    (outside / "pack").write_text("p")
    (outside / "pack").chmod(0o444)
    os.link(outside / "pack", deep / "pack")  # git clone --local hard-links objects from the cache
    (deep / "cache").symlink_to(outside, target_is_directory=True)
    outside.chmod(0o555)
    for d in (deep, deep.parent, tmp_path / "rd/workspace"):
        d.chmod(0o555)
    remove_tree(tmp_path / "rd")
    assert not (tmp_path / "rd").exists()
    # only the tree's own directories are made writable: not one it links to, nor a file it shares
    assert stat.S_IMODE(outside.stat().st_mode) == 0o555
    assert stat.S_IMODE((outside / "pack").stat().st_mode) == 0o444
    outside.chmod(0o755)


def _cpu_short_hidden_tests_task(tmp_path) -> Task:
    raw = {"id": "t", "family": "bug", "base": "a" * 40, "prompt": "p", "grader": "dokimi:hidden_tests",
           "hidden_tests": ["tests/test_a.py"], "host": {"min_cpus": 4}}
    return Task(id="t", raw=raw, dir=tmp_path / "t")


@pytest.mark.parametrize(("first", "second", "verdict"), [
    (True, True, "unsupported"),
    (True, False, "flaky"),
    (True, None, "flaky"),  # None: the second run could not be graded
    (False, True, "broken"),  # the first oracle run misses the gate: a problem, before both
])
def test_an_oracle_run_twice_on_a_host_short_only_on_cpus_reports_what_it_observed(tmp_path, monkeypatch, first,
                                                                                   second, verdict):
    """Contract §4.3: two oracle runs that differ make the task flaky. The host misses only CPUs, so the oracle runs
    (twice) and only the null step is skipped; a flake seen there is the task's, as a broken oracle is."""
    passes = {"t__oracle": first, "t__oracle2": second}

    def step(ctx, task, rd, kind, run_it, net, res):
        if run_it and passes[rd.name] is not None:
            res[kind] = {"status": "graded", "success": passes[rd.name], "pass": passes[rd.name]}
            if not passes[rd.name]:
                res["problems"].append(f"{kind}: does not pass the gate")
        elif run_it:
            res["problems"].append(f"{kind}: the daemon went away")

    monkeypatch.setattr(selfcheck, "_check_step", step)
    monkeypatch.setattr(selfcheck, "isolation_probe", lambda *a, **k: [])
    ctx = SimpleNamespace(manifest=SimpleNamespace(image=None), base_gaps=dict)
    res = selfcheck.check_task(ctx, _cpu_short_hidden_tests_task(tmp_path), tmp_path / "check", host={"cpus": 2})
    assert res["verdict"] == verdict
    assert "null" not in res  # the host cannot show the bug: the null step is skipped in every case
    if verdict == "flaky":
        assert res["problems"] == [f"flaky: the two oracle runs differ: graded, pass True (n_passed None, n_failed "
                                   f"None, n_errors None, n_skipped None) then "
                                   f"{'graded, pass False (n_passed None, n_failed None, n_errors None, n_skipped None)' if second is False else 'not graded'}"]
    elif verdict == "unsupported":
        assert res["unsupported_by"] == "host" and res["problems"][0].startswith("host: needs min_cpus 4")
