# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2196: a ``repo run`` refused between the batch lock and the first cell leaves nothing of its own behind (contract §4):
a new batch directory goes, an earlier one keeps every entry it had, and a run that started a cell or recorded spend
keeps everything."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from cli_inprocess import run_main
from dokimi.commands.repo_run_cleanup import hold_batch
from dokimi.files import InputError
from dokimi.repos import batch_hold
from dokimi.repos.container import ContainerResult, DockerError
from repo_eval_fixture import KEPT_LOCK, PROFILE, FakeRunner, cli_parser, fake_harness, git, make_repo, write

_BAD_HOST = {"family": "fix", "grader": "calc", "gate": ["tests_pass"], "setup_patch": "setup.patch",
             "prompt": "Fix add().", "host": "bogus"}


@pytest.fixture
def s(tmp_path, monkeypatch):
    root, base = make_repo(tmp_path, {"bad_host": _BAD_HOST})
    exe, profile = fake_harness(tmp_path)
    runner = FakeRunner()
    monkeypatch.setattr("dokimi.repos.container.DockerRunner", lambda *a, **k: runner)
    monkeypatch.setenv("FAKE_ACTION", "fix")
    return SimpleNamespace(tmp=tmp_path, root=root, base=base, exe=exe, profile=profile, runner=runner,
                           out=tmp_path / "runs", batch=tmp_path / "runs" / "b1")


def _argv(s, *extra, arm="guidance:none", task="fix_add", source=None, network=True):
    argv = ["repo", "run", source or f"{s.root}@HEAD", "--manifest", ".agent-eval/repo-eval.yaml", "--harness",
            str(s.profile), "--bin", str(s.exe), "--model", "m-1", "--name", "b1", "--out-dir", str(s.out),
            "--cache-root", str(s.tmp / "caches"), "--arm", arm, "--task", task, *extra]
    return [*argv, "--agent-network", "host"] if network else argv


def _run(s, *extra, **kw) -> tuple[int, str]:
    """``(exit code, the refusal's text)``; the text of a `✗` line is on stderr, a usage error's in its exception."""
    args = cli_parser().parse_args(_argv(s, *extra, **kw))
    try:
        args.func(args)
    except InputError as exc:
        return 2, str(exc)
    except SystemExit as exc:
        return exc.code, getattr(exc, "message", "")
    return 0, ""


def _names(path: Path) -> list[str]:
    return sorted(p.relative_to(path).as_posix() for p in path.rglob("*"))


def _files(path: Path) -> dict[str, bytes]:
    """The batch's records that a refused run must not change."""
    return {p.relative_to(path).as_posix(): p.read_bytes() for p in path.rglob("*.json")
            if p.name in ("batch.json", "spend.json", "result.json", "skills.json")}


def _earlier_batch(s) -> None:
    """A batch with one finished cell, without the probe files, so a later run that writes them added them."""
    assert _run(s)[0] == 0
    shutil.rmtree(s.batch / "_eval" / "probe")
    (s.batch / "_eval" / "version.out").unlink()
    (s.batch / "_eval" / "version.err").unlink()


def _fail_version(s, monkeypatch):
    real = s.runner.run

    def run(spec, **kw):
        if "--version" not in spec.argv:
            return real(spec, **kw)
        kw["stdout"].write_text("")
        kw["stderr"].write_text("no such harness")
        return ContainerResult(returncode=1, timed_out=False, wall_s=0.0)

    monkeypatch.setattr(s.runner, "run", run)


def _leak(s, monkeypatch):
    monkeypatch.setattr(s.runner, "leak", True)


def _no_build(s, monkeypatch):
    def build(*a, **k):
        raise DockerError("docker build failed")

    monkeypatch.setattr(s.runner, "build", build)


def _malformed_mcp(s, monkeypatch):
    write(s.root, ".mcp.json", "[]")
    git(s.root, "add", "-A")
    git(s.root, "commit", "-qm", "mcp")
    write(s.root, ".agent-eval/tasks/bad_mcp/task.json", json.dumps(
        {"id": "bad_mcp", "base": git(s.root, "rev-parse", "HEAD"), **_BAD_HOST, "host": {}}))
    shutil.copy(s.root / ".agent-eval/tasks/fix_add/setup.patch", s.root / ".agent-eval/tasks/bad_mcp/setup.patch")
    git(s.root, "rm", "-q", ".mcp.json")
    git(s.root, "add", "-A")
    git(s.root, "commit", "-qm", "bad mcp task")
    s.profile.write_text(yaml.safe_dump({**PROFILE, "args_if_present": {".mcp.json": ["--mcp-config", ".mcp.json"]}}),
                         encoding="utf-8")


def _nothing(s, monkeypatch):
    pass


# name -> (what breaks, the refused run's arguments, exit code, a part of the refusal)
REFUSALS = {
    "unknown task": (_nothing, {"task": "nope"}, 1, "no such task(s)"),
    "arm without a skill": (_nothing, {"arm": "skill:nope"}, 1, "no SKILL.md"),
    "repeated model": (_nothing, {"extra": ["--model", "m-1"]}, 1, "is planned 2 times"),
    "repeated task": (_nothing, {"extra": ["--task", "fix_add"]}, 1, "is planned 2 times"),
    "missing image": (_nothing, {"extra": ["--image", "no-such:image"]}, 1, "--image no-such:image does not exist"),
    "failed build": (_no_build, {"extra": ["--rebuild-image"]}, 5, "docker build failed"),
    "bad host": (_nothing, {"task": "bad_host"}, 1, "host must be an object"),
    "bad mcp config": (_malformed_mcp, {"task": "bad_mcp"}, 2, "not a JSON object"),
    "no agent network": (_nothing, {"network": False}, 1, "--egress-proxy"),
    "harness does not run": (_fail_version, {}, 1, "does not run in"),
    "container not isolated": (_leak, {}, 1, "not isolated"),
}


@pytest.mark.parametrize("start", ["new", "empty", "earlier"])
@pytest.mark.parametrize("case", REFUSALS)
def test_a_refusal_before_the_first_cell_leaves_the_batch_as_it_was_and_the_name_usable(s, monkeypatch, capsys,
                                                                                          case, start):
    broken, how, code, text = REFUSALS[case]
    if start == "empty":
        s.batch.mkdir(parents=True)
    if broken is _malformed_mcp:  # its commits move HEAD, which an earlier batch is pinned to
        broken(s, monkeypatch)
        broken = _nothing
    if start == "earlier":
        _earlier_batch(s)
    with monkeypatch.context() as m:
        broken(s, m)
        before = (_names(s.batch), _files(s.batch))
        how = dict(how)
        got, message = _run(s, *how.pop("extra", []), **how)
    assert got == code
    assert text in message + capsys.readouterr().err
    assert s.batch.is_dir() is (start != "new" or bool(KEPT_LOCK))
    assert s.out.is_dir()  # the --out-dir parent is kept, as `eval check` keeps it
    assert (_names(s.batch), _files(s.batch)) == (sorted({*before[0], *KEPT_LOCK}), before[1])
    assert _run(s)[0] == 0  # the same --name, with the input fixed
    assert list(s.batch.glob("*/result.json"))


def test_a_pin_mismatch_on_a_resume_leaves_no_staged_content(s, capsys):
    _earlier_batch(s)
    first = git(s.root, "rev-parse", "HEAD")
    write(s.root, ".agent-eval/grade.py", (s.root / ".agent-eval/grade.py").read_text(encoding="utf-8") + "\n# v2\n")
    git(s.root, "commit", "-qam", "graders v2")
    before = (_names(s.batch), _files(s.batch))
    code, _ = _run(s)
    assert code == 1
    assert "use another --name" in capsys.readouterr().err
    assert (_names(s.batch), _files(s.batch)) == before  # no `_eval/content.next`
    assert _run(s, source=f"{s.root}@{first}")[0] == 0


def test_a_resume_that_swaps_an_arms_skills_leaves_the_batch_as_it_was(s, capsys):
    skill = s.tmp / "skills" / "x" / "SKILL.md"
    write(skill.parent, "SKILL.md", "---\nname: x\ndescription: d\n---\nfirst\n")
    arm = f"skill:{skill.parent.as_posix()}"
    assert _run(s, arm=arm)[0] == 0
    shutil.rmtree(s.batch / "_eval" / "probe")
    skill.write_text("---\nname: x\ndescription: d\n---\nsecond\n", encoding="utf-8")
    before = (_names(s.batch), _files(s.batch))
    assert _run(s, arm=arm)[0] == 1
    assert "ran arm" in capsys.readouterr().err
    assert (_names(s.batch), _files(s.batch)) == before


def test_a_resume_with_another_execution_is_refused_and_adds_nothing(s, capsys):
    _earlier_batch(s)
    before = (_names(s.batch), _files(s.batch))
    assert _run(s, "--tools", "none")[0] == 1
    assert "another execution" in capsys.readouterr().err
    assert (_names(s.batch), _files(s.batch)) == before


def test_a_cell_a_killed_force_run_left_aside_is_put_back_and_kept(s, capsys):
    _earlier_batch(s)
    (cell,) = [p for p in s.batch.iterdir() if p.name != "_eval"]
    result = (cell / "result.json").read_bytes()
    (s.batch / "_eval" / "replaced").mkdir()
    cell.rename(s.batch / "_eval" / "replaced" / cell.name)
    write(cell, "agent.stderr", "the killed rerun\n")
    (s.batch / "_eval" / "spend.json").write_text("x", encoding="utf-8")  # refused after the cell is put back
    assert _run(s, "--max-usd", "1")[0] == 1
    assert "cannot read the batch spend" in capsys.readouterr().err
    assert (cell / "result.json").read_bytes() == result  # new at this path, and not this run's
    assert (s.batch / "_eval" / "unfinished" / cell.name / "agent.stderr").read_text(encoding="utf-8")
    assert not (s.batch / "_eval" / "probe").exists()  # a cell put back is no started cell


def test_a_users_file_stays_and_only_what_the_run_added_goes(s):
    write(s.batch, "notes.txt", "mine\n")
    write(s.batch, "_eval/mine.txt", "mine\n")
    assert _run(s, task="nope")[0] == 1
    assert _names(s.batch) == sorted({"_eval", "_eval/mine.txt", "notes.txt", *KEPT_LOCK})


def test_a_lock_file_that_was_there_stays(s):
    write(s.batch, "_eval/lock", "")
    assert _run(s, task="nope")[0] == 1
    assert _names(s.batch) == ["_eval", "_eval/lock"]


@pytest.mark.parametrize("held_by_other", ["before the run", "after this run made the directory"])
def test_a_busy_batch_loses_nothing_to_the_run_that_never_held_its_lock(s, monkeypatch, capsys, held_by_other):
    from dokimi.repos import runner

    real = runner.batch_lock

    @contextlib.contextmanager
    def taken_first(batch_dir):
        with real(batch_dir), real(batch_dir):  # the outer hold is the other run's
            yield

    held = contextlib.nullcontext()
    if held_by_other == "before the run":
        held = real(s.batch)
    else:
        monkeypatch.setattr(runner, "batch_lock", taken_first)
    with held:
        assert _run(s)[0] == 1
    assert "in use by another" in capsys.readouterr().err
    assert _names(s.batch) == ["_eval", "_eval/lock"]


@pytest.mark.skipif(sys.platform == "win32", reason="an open lock file cannot be unlinked there")
@pytest.mark.parametrize("remade", [False, True], ids=["removed", "removed and made again"])
def test_a_run_that_opened_the_lock_before_a_refusal_removed_it_still_excludes_a_third(tmp_path, monkeypatch, remade):
    batch = tmp_path / "runs" / "b1"
    refused = contextlib.ExitStack()
    hold_batch(refused, batch_hold.batch_lock(batch), batch, "claude")
    real = batch_hold._lock_file

    def after_the_refusal(f):  # the second run has opened the lock file and not yet locked it
        monkeypatch.setattr(batch_hold, "_lock_file", real)
        with pytest.raises(ValueError, match="refused"), refused:
            raise ValueError("refused")
        assert not batch.exists()
        if remade:
            write(batch, "_eval/lock", "")
        real(f)

    monkeypatch.setattr(batch_hold, "_lock_file", after_the_refusal)
    with batch_hold.batch_lock(batch), pytest.raises(batch_hold.BatchBusy), batch_hold.batch_lock(batch):
        pass


@pytest.mark.parametrize("call", ["mkdir", "open"])
def test_the_lock_is_taken_when_its_directory_is_removed_while_it_is_opened(tmp_path, monkeypatch, call):
    real_mkdir, hit = Path.mkdir, []

    def mkdir(self, *a, **k):
        if call == "mkdir" and self.name == "_eval" and not hit:
            hit.append(self)
            raise FileExistsError(17, "there, then removed", str(self))  # what a removal inside `mkdir` raises
        real_mkdir(self, *a, **k)

    def opened(path, *a, **k):
        if call == "open" and not hit:
            hit.append(path)
            path.parent.rmdir()
        return open(path, *a, **k)

    monkeypatch.setattr(Path, "mkdir", mkdir)
    monkeypatch.setattr(batch_hold, "open", opened, raising=False)
    with batch_hold.batch_lock(tmp_path):
        assert (tmp_path / "_eval" / "lock").is_file()
    assert hit


def test_a_lock_path_that_cannot_be_made_raises_its_own_error(tmp_path):
    write(tmp_path, "_eval", "a file\n")
    with pytest.raises(FileExistsError), batch_hold.batch_lock(tmp_path):
        pass


@pytest.mark.skipif(sys.platform == "win32", reason="an open lock file cannot be unlinked there")
def test_a_lock_that_is_removed_every_time_is_reported_busy(tmp_path, monkeypatch):
    real = batch_hold._lock_file

    def removed(f):
        real(f)
        (tmp_path / "_eval" / "lock").unlink()

    monkeypatch.setattr(batch_hold, "_lock_file", removed)
    with pytest.raises(batch_hold.BatchBusy, match="in use by another"), batch_hold.batch_lock(tmp_path):
        pass


@pytest.mark.parametrize("held", [False, True], ids=["free", "held"])
def test_on_windows_the_lock_is_one_byte_at_the_start_taken_without_waiting(tmp_path, monkeypatch, held):
    calls = []

    def locking(fd, mode, size):
        calls.append((mode, size, os.lseek(fd, 0, os.SEEK_CUR)))
        if held:
            raise PermissionError(13, "locked")

    monkeypatch.setattr(batch_hold, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(locking=locking, LK_NBLCK=2))
    write(tmp_path, "_eval/lock", "not empty")  # `a+` opens at the end of the file
    busy = pytest.raises(batch_hold.BatchBusy) if held else contextlib.nullcontext()
    with busy, batch_hold.batch_lock(tmp_path):
        pass
    assert calls == [(2, 1, 0)]


@pytest.mark.parametrize(("task", "code"), [("fix_add", 0), ("nope", 1)], ids=["runs", "refused"])
def test_a_batch_whose_earlier_entries_cannot_be_listed_runs_and_loses_nothing(s, task, code):
    write(s.batch, "_eval/replaced", "a file\n")  # listing it fails, so what was there is unknown
    assert _run(s, task=task)[0] == code
    assert (s.batch / "_eval" / "batch.json").is_file()


@pytest.mark.parametrize("stuck", ["lock", "batch.json"])  # an open lock file cannot be unlinked on Windows
def test_a_removal_that_fails_keeps_the_refusal_and_the_other_removals(s, monkeypatch, capsys, stuck):
    real = Path.unlink

    def unlink(self, *a, **k):
        if self.name == stuck:
            raise PermissionError(13, "in use", str(self))
        real(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", unlink)
    assert _run(s, task="nope")[0] == 1
    assert "no such task(s)" in capsys.readouterr().err
    assert _names(s.batch) == sorted({"_eval", f"_eval/{stuck}", *KEPT_LOCK})


def test_a_record_that_cannot_be_read_during_the_removal_keeps_the_refusal(s, monkeypatch, capsys):
    def unreadable(*a):
        raise PermissionError(13, "denied")

    monkeypatch.setattr("dokimi.commands.repo_run_cleanup._may_have_paid", unreadable)
    assert _run(s, task="nope")[0] == 1
    assert "no such task(s)" in capsys.readouterr().err


def test_an_out_dir_that_is_a_file_is_reported_on_the_path_of_the_lock(s, capsys):
    s.out.write_text("x", encoding="utf-8")
    assert _run(s)[0] == 1
    assert str(s.batch.resolve() / "_eval") in capsys.readouterr().err


@pytest.mark.parametrize("earlier", [False, True], ids=["new", "earlier"])
def test_a_ctrl_c_before_the_first_cell_leaves_the_batch_as_it_was(s, monkeypatch, earlier):
    if earlier:
        _earlier_batch(s)
    before = _names(s.batch)

    def interrupted(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr("dokimi.repos.selfcheck.isolation_probe", interrupted)
    with pytest.raises(KeyboardInterrupt):
        _run(s)
    assert _names(s.batch) == sorted({*before, *KEPT_LOCK})
    assert s.batch.exists() is (earlier or bool(KEPT_LOCK))


@pytest.mark.parametrize("start", ["new", "earlier", "force"])
def test_a_ctrl_c_after_a_cell_started_keeps_everything(s, monkeypatch, start):
    if start != "new":
        _earlier_batch(s)
    real = s.runner.run

    def run(spec, **kw):
        if "-agent-" in spec.name:
            raise KeyboardInterrupt
        return real(spec, **kw)

    monkeypatch.setattr(s.runner, "run", run)
    extra = ["--force"] if start == "force" else ["--reps", "2"]
    with pytest.raises(KeyboardInterrupt):
        _run(s, *extra)
    assert (s.batch / "_eval" / "probe").is_dir()  # added by the interrupted run, and kept


def test_spend_recorded_before_the_first_cell_keeps_everything(s, monkeypatch):
    monkeypatch.setattr("dokimi.commands.repo_run.check_container_signed_in", lambda *a: 0.04)

    def interrupted(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr("dokimi.repos.runner._run_cells", interrupted)
    with pytest.raises(KeyboardInterrupt):
        _run(s)
    assert json.loads((s.batch / "_eval" / "spend.json").read_text(encoding="utf-8"))["spent_usd"] == 0.04


def _sign_in_answers(s, monkeypatch, stdout: str, interrupt: bool):
    monkeypatch.delenv("DOKIMI_NO_PREFLIGHT", raising=False)
    real = s.runner.run

    def run(spec, **kw):
        if "sign-in" not in spec.name:
            return real(spec, **kw)
        kw["stdout"].write_text(stdout, encoding="utf-8")
        kw["stderr"].write_text("Not logged in" if not interrupt else "", encoding="utf-8")
        if interrupt:
            raise KeyboardInterrupt
        return ContainerResult(returncode=1, timed_out=False, wall_s=0.0)

    monkeypatch.setattr(s.runner, "run", run)


def _reply(cost: float) -> str:
    return json.dumps({"type": "result", "subtype": "success", "is_error": True, "result": "Not logged in",
                       "total_cost_usd": cost}) + "\n"


_STARTED = json.dumps({"type": "system", "subtype": "init"}) + "\n"


@pytest.mark.parametrize(("stdout", "interrupt", "kept"), [
    ("", False, False),
    ("Not logged in\n", False, False),
    (_reply(0.0), False, False),
    (_reply(0.2), False, True),
    ("", True, False),
    (_STARTED, True, True),
], ids=["no reply", "not signed in", "no cost", "a cost", "interrupted, no trace", "interrupted mid call"])
def test_the_sign_in_trace_stays_only_when_it_may_record_a_paid_call(s, monkeypatch, stdout, interrupt, kept):
    _sign_in_answers(s, monkeypatch, stdout, interrupt)
    if interrupt:
        with pytest.raises(KeyboardInterrupt):
            _run(s)
    else:
        assert _run(s)[0] == 2
    trace = s.batch / "_eval" / "sign-in" / "agent.stdout"
    assert trace.is_file() is kept
    assert s.batch.exists() is (kept or bool(KEPT_LOCK))
    assert not (s.batch / "_eval" / "batch.json").exists()


def test_a_task_json_symlink_refused_once_runs_after_it_is_restored(s, capsys):
    task = s.root / ".agent-eval/tasks/fix_add/task.json"
    text = task.read_text(encoding="utf-8")
    task.unlink()
    try:
        task.symlink_to(".")
    except OSError:
        pytest.skip("symlinks cannot be made here")
    assert _run(s, source=str(s.root))[0] == 1
    task.unlink()
    task.write_text(text, encoding="utf-8")
    assert _run(s, source=str(s.root))[0] == 0, capsys.readouterr().err  # issue #1311, scenario 4


def test_the_json_document_of_a_refused_run_names_only_a_batch_directory_that_is_there(s):
    def document(task):
        res = run_main([*_argv(s, task=task), "--json"])
        return res.returncode, json.loads(res.stdout)

    code, doc = document("nope")
    assert code == 1 and doc["verdict"] == "invalid"
    assert doc["artifacts"] == ({"batch_dir": str(s.batch.resolve())} if KEPT_LOCK else {})
    assert doc["cost"]["spent_usd"] == 0.0
    assert document("fix_add")[0] == 0
    code, doc = document("nope")
    assert code == 1 and doc["artifacts"] == {"batch_dir": str(s.batch.resolve())}
