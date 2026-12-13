# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from dokimi.artifacts import load_artifact
from dokimi.commands.tasks_checkpoint import locked_run
from dokimi.files import InputError
from dokimi.harnesses import container_agent, docker_solver, task_journal
from dokimi.harnesses.docker_solver import DockerSolverHarness
from dokimi.harnesses.models import HarnessResult
from dokimi.harnesses.regrade import recover_submission, regrade
from dokimi.harnesses.runner import TaskSuiteRunner
from dokimi.harnesses.submission import capture_submission, declared_files
from dokimi.harnesses.task_identity import input_digest
from dokimi.harnesses.task_journal import TaskJournal, reusable
from dokimi.harnesses.tasks import load_task
from docker_cli_fake import DockerCLI, reply


@pytest.fixture
def suite(tmp_path):
    task = tmp_path / "book"
    (task / "tests").mkdir(parents=True)
    (task / "solution").mkdir()
    (task / "instruction.md").write_text("Write answer.txt")
    (task / "tests/test.sh").write_text("exit 1")
    (task / "solution/solve.sh").write_text("echo answer >/app/answer.txt")
    (task / "task.toml").write_text(f'[environment]\nworkdir="/app"\ndocker_image="sha256:{"1" * 64}"\n'
                                    '[verifier]\nsubmission_files=["answer.txt"]\n')
    return TaskSuiteRunner([load_task(task)], ["docker-oracle"], output_root=tmp_path / "output", repeats=3)


def test_resume_after_two_rows_reuses_zero_and_one_without_replacing_evidence(suite, monkeypatch):
    suite.journal = TaskJournal.open(suite)
    calls = []
    def solve(self, task, *, output_dir, **kw):
        calls.append(output_dir)
        reward = int(len(calls) > 1)
        return HarnessResult(self.harness_id, task.name, [], 0, .5, reward, bool(reward), output_dir=str(output_dir))
    monkeypatch.setattr(DockerSolverHarness, "run", solve)
    def interrupt(row):
        if row["repeat"] == 2:
            raise KeyboardInterrupt
    suite.on_row = interrupt
    with pytest.raises(KeyboardInterrupt):
        suite.run()
    first = [(p / "row.json").read_bytes() for p in calls]
    resumed = replace(suite, on_row=lambda r: None)
    resumed.journal = TaskJournal.open(resumed)
    output = resumed.run()
    assert [r["reward"] for r in output["results"]] == [0, 1, 1]
    assert [r["repeat"] for r in output["results"]] == [1, 2, 3]
    assert len(calls) == 3
    assert first == [(p / "row.json").read_bytes() for p in calls[:2]]
    path = calls[0] / "row.json"
    saved = json.loads(path.read_text())
    saved["data"]["row"]["reward"] = 1
    path.write_text(json.dumps(saved))
    with pytest.raises(InputError, match="corrupt cell"):
        resumed.run()


@pytest.mark.parametrize(("changed", "key"), [("model", "model"), ("network", "network"), ("verifier", "tasks"),
                                              ("skill", "harnesses"), ("routing", "routing"), ("commit", "commit")])
def test_mismatched_plan_refused_before_execution(suite, tmp_path, monkeypatch, changed, key):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    skill = tmp_path / "seed"
    skill.mkdir()
    (skill / "SKILL.md").write_text("# Seed")
    suite.harnesses = [f"docker-claude-skill:{skill}"]
    TaskJournal.open(suite)
    if changed == "model":
        suite.model = "other"
    elif changed == "network":
        suite.network = ("none",)
    elif changed == "routing":
        monkeypatch.setenv("AWS_REGION", "changed")
    elif changed == "verifier":
        (suite.tasks[0].tests_dir / "test.sh").write_text("exit 0")
    elif changed == "commit":
        stamp = task_journal.envelope("task_journal")
        monkeypatch.setattr(task_journal, "envelope", lambda kind: {**stamp, "dokimi_commit": "other"})
    else:
        (skill / "tool.py").write_text("print(1)")
    with pytest.raises(InputError, match=f"identity differs from .* in: {key};"):
        TaskJournal.open(suite)


def test_lock_rejects_concurrent_writer_and_releases_on_interrupt(tmp_path):
    with pytest.raises(KeyboardInterrupt), locked_run(tmp_path):
        with pytest.raises(InputError, match="in use"), locked_run(tmp_path):
            pytest.fail("two active writers")
        raise KeyboardInterrupt
    with locked_run(tmp_path):
        assert tmp_path.exists()


@pytest.mark.parametrize("conflict", ["dry", "unpinned", "nested", "invalid", "symlink", "template", "orphan"])
def test_refused_plan(suite, conflict):
    if conflict == "dry":
        suite.dry_run = True
    elif conflict == "unpinned":
        suite.tasks[0].environment.update(docker_image="latest")
    elif conflict == "nested":
        suite.output_root = suite.tasks[0].path
    elif conflict == "invalid":
        suite.tasks[0].verifier.update(submission_files=["../outside"])
    elif conflict == "symlink":
        (suite.tasks[0].path / "link").symlink_to(__file__)
    elif conflict == "template":
        suite.command_template = "echo {task}"
    else:
        (suite.output_root / "journal/lost").mkdir(parents=True)
    with pytest.raises(InputError):
        TaskJournal.open(suite)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
@pytest.mark.parametrize("fifo_is_root", [False, True])
def test_input_digest_rejects_fifos(tmp_path, fifo_is_root):
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    with pytest.raises(InputError, match=r"self-contained regular files: .*pipe"):
        input_digest(fifo if fifo_is_root else tmp_path)


@pytest.mark.parametrize("returncode,reward,metrics", [
    (124, 0, {}), (0, None, {}), (0, True, {}), (0, 0, {"solver_error": "stopped"}),
    (0, 1, {"recompile_failed": ["cc"]}), (0, 0, {"error": "no verifier"}),
])
def test_failed_attempt_is_not_reused(returncode, reward, metrics):
    assert not reusable({"returncode": returncode, "reward": reward, "metrics": metrics})


def test_regrade_uses_captured_bytes_or_absence_and_retains_original_cost(suite, monkeypatch):
    task = suite.tasks[0]
    task.verifier["submission_files"] += ["missing.txt"]
    journal = TaskJournal.open(suite)
    identity = journal.identity(task.name, "docker-oracle", 1)
    attempt = journal.start(identity)
    from dokimi import process
    def docker(argv, log, **kw):
        if argv[0] == "cp":
            Path(argv[-1]).write_bytes(b"original")
        return process.Completed((), 42 if argv[-1] == "/app/missing.txt" else 0)
    capture_submission(task, "container", attempt, identity, docker, None, {"cost_usd": .04})
    path = attempt / "submission.json"
    before = path.read_bytes()
    def verified(self, task, *, output_dir):
        assert self.mode == "regrade"
        assert (self.replay_files / "answer.txt").read_bytes() == b"original"
        assert not (self.replay_files / "missing.txt").exists()
        return HarnessResult(self.harness_id, task.name, [], 0, .5, 1, True)
    real_run = DockerSolverHarness.run
    monkeypatch.setattr(DockerSolverHarness, "run", verified)
    original = regrade(path, task, attempt / "original")
    assert not original["data"]["verifier_changed"]
    (task.tests_dir / "test.sh").write_text("exit 0")
    new = regrade(path, task, attempt / "new")
    assert new["data"]["additional_model_calls"] == new["data"]["additional_model_usd"] == 0
    assert new["data"]["verifier_changed"] and new["data"]["result"]["reward"] == 1
    assert path.read_bytes() == before
    assert load_artifact("task_journal", path)["data"]["solver_usage"]["cost_usd"] == .04
    with monkeypatch.context() as m:
        # Enter the real harness while replacing only its image lookup.
        m.setattr(DockerSolverHarness, "run", real_run)
        def broken_image(*args):
            raise RuntimeError("Docker unavailable")
        m.setattr(DockerSolverHarness, "_ready_image", broken_image)
        failed = regrade(path, task, attempt / "failed")
        result = failed["data"]["result"]
        assert result["reward"] is None and result["returncode"] == 1
        assert "Docker unavailable" in result["metrics"]["error"]
        assert load_artifact("task_journal", attempt / "failed/regrade.json") == failed
    unexpected = attempt / "submission/missing.txt"
    unexpected.write_text("added after capture")
    with pytest.raises(InputError, match="unexpectedly present.*missing.txt"):
        regrade(path, task, attempt / "unexpected")
    assert not (attempt / "unexpected").exists()
    unexpected.unlink()
    (attempt / "submission/answer.txt").write_text("corrupt")
    with pytest.raises(InputError, match="digest mismatch"):
        regrade(path, task, attempt / "corrupt")
    assert not (attempt / "corrupt").exists()
    (task.path / "instruction.md").write_text("different question")
    with pytest.raises(InputError, match="task identity"):
        regrade(path, task, attempt / "different")


def test_undeclared_and_unsupported_submission(suite):
    task = suite.tasks[0]
    task.verifier.clear()
    assert declared_files(task) == []
    task.verifier.update(submission_files=["file", "file"])
    with pytest.raises(InputError, match="duplicate"):
        declared_files(task)
    task.verifier.update(submission_files=["file"])
    task.environment["workdir"] = "/other"
    with pytest.raises(InputError, match="workdir"):
        declared_files(task)


@pytest.mark.parametrize("verify_egress", [None, {"status": "ok"}])
def test_recovery_keeps_the_retry_verifier_network_and_original_solve(suite, monkeypatch, verify_egress):
    task = suite.tasks[0]
    journal = TaskJournal.open(suite)
    identity = journal.identity(task.name, "docker-oracle", 1)
    first = journal.start(identity)
    recovery = journal.start(identity)
    old_network = {
        "solve": {"mode": "allowlist", "hosts": ["solver.example:443"]},
        "solve_enforced": True,
        "skill": {"declared": "allowlist:solver.example"},
        "verify": {"mode": "allowlist", "source": "failed attempt"},
        "verify_egress": {"status": "unknown"},
    }
    new_network = {
        "solve": {"mode": "none"}, "solve_enforced": False, "skill": None,
        "verify": {"mode": "allowlist", "source": "retry"},
    }
    if verify_egress is not None:
        new_network["verify_egress"] = verify_egress

    def docker(argv, log, **kwargs):
        if argv[0] == "cp":
            Path(argv[-1]).write_text("saved answer", encoding="utf-8")
        return reply()

    capture_submission(task, "container", first, identity, docker, None, {"cost_usd": .04})
    original = HarnessResult("docker-oracle", task.name, [], 1, .5, None, False,
                             metrics={"network": old_network, "error": "verifier failed"})
    journal.record(first, identity, {**original.as_dict(), "repeat": 1})

    def verify(self, task, *, output_dir):
        return HarnessResult(self.harness_id, task.name, [], 0, .5, 1, True,
                             metrics={"network": new_network})

    monkeypatch.setattr(DockerSolverHarness, "run", verify)
    recovered = recover_submission(first / "submission.json", task, identity, recovery, DockerCLI())
    assert recovered["reward"] == 1
    assert recovered["metrics"]["cost_usd"] == .04
    assert recovered["metrics"]["network"] == {
        **new_network, **{key: old_network[key] for key in ("solve", "solve_enforced", "skill")},
    }
    receipt = load_artifact("task_journal", recovery / "verification/regrade.json")
    assert receipt["data"]["result"]["metrics"]["network"] == new_network


def test_resume_after_network_exhaustion_includes_already_scored_later_cells(suite, monkeypatch):
    from dokimi.harnesses.models import DockerAddressPoolExhausted

    suite.journal = TaskJournal.open(suite)
    calls = []
    def solve(self, task, *, output_dir, **kwargs):
        calls.append(output_dir)
        if len(calls) == 1:
            raise RuntimeError("temporary setup failure")
        if len(calls) == 4:
            raise DockerAddressPoolExhausted("no networks available")
        return HarnessResult(self.harness_id, task.name, [], 0, .5, 1, True, output_dir=str(output_dir))

    monkeypatch.setattr(DockerSolverHarness, "run", solve)
    first = suite.run()
    assert [r["reward"] for r in first["results"]] == [None, 1, 1]
    again = suite.run()
    assert len(calls) == 4
    assert again["results"][0]["metrics"]["setup_error_code"] == DockerAddressPoolExhausted.code
    assert again["results"][1:] == first["results"][1:]
    assert not again.get("unattempted")


@pytest.fixture
def claude_resume(suite, tmp_path, monkeypatch):
    def operator_env():
        return {"ANTHROPIC_API_KEY": "test-key"}

    monkeypatch.setattr(docker_solver, "operator_source_env", operator_env)
    monkeypatch.setattr(task_journal, "operator_source_env", operator_env)
    monkeypatch.setattr(container_agent, "claude_binary", lambda: tmp_path / "claude")
    suite.harnesses = ["docker-claude"]
    suite.repeats = 1
    suite.journal = TaskJournal.open(suite)
    task = suite.tasks[0]

    def submission_io(call):
        if call.argv[1:3] == ("image", "inspect"):
            return reply(json.dumps({"id": task.docker_image}))
        if call.argv[1] == "cp" and call.argv[-2].endswith(":/app/answer.txt"):
            Path(call.argv[-1]).write_text("saved answer")
        return None

    suite.runner = DockerCLI(
        reward=None, solver=json.dumps({"type": "result", "total_cost_usd": .0731}), answer=submission_io,
    )
    return suite, suite.runner, submission_io


def test_resumable_nonregular_submission_keeps_verifier_verdict(claude_resume):
    """Declared regular files enable regrading, while resume keeps completed verdicts."""
    suite, cli, submission_io = claude_resume
    cli.reward = "0"
    suite.tasks[0].verifier["submission_files"] = ["answer.txt", "extra.txt"]
    suite.journal = TaskJournal.open(suite)

    def nonregular(call):
        if call.argv[1] == "exec" and call.argv[-1] == "/app/extra.txt":
            return reply(returncode=43)
        return submission_io(call)

    cli.answer = nonregular
    row, = suite.run()["results"]
    assert row["reward"] == 0
    assert row["metrics"]["cost_usd"] == .0731
    assert not (Path(row["output_dir"]) / "submission.json").exists()
    assert not (Path(row["output_dir"]) / "submission").exists()
    assert suite.run()["results"] == [row]
    assert len(cli.solver_calls()) == 1


@pytest.mark.parametrize("step, status", [("exec", 1), ("exec", 124), ("cp", 1)])
def test_resumable_submission_transport_failure_is_retryable(claude_resume, step, status):
    suite, cli, submission_io = claude_resume
    cli.reward = "0"

    def transport_error(call):
        if call.argv[1] == step and any(arg.endswith("/app/answer.txt") for arg in call.argv):
            return reply(returncode=status, timed_out=status == 124)
        return submission_io(call)

    cli.answer = transport_error
    row, = suite.run()["results"]
    assert row["reward"] is None
    assert "see run.log" in row["metrics"]["error"]
    assert not (Path(row["output_dir"]) / "submission.json").exists()
    suite.run()
    assert len(cli.solver_calls()) == 2


@pytest.mark.skipif(os.name == "nt", reason="Windows chmod does not retain Unix mode 000")
def test_regrade_restores_unreadable_submission_mode(claude_resume):
    """Harbor regular submission files retain their original mode on replay."""
    suite, cli, submission_io = claude_resume
    cli.reward = "0"
    task = suite.tasks[0]

    def mode_io(call):
        result = submission_io(call)
        if call.argv[1] == "cp" and call.argv[-2].endswith(":/app/answer.txt"):
            Path(call.argv[-1]).chmod(0)
        if call.argv[1] == "cp" and call.argv[-1].endswith(":/app/answer.txt"):
            path = Path(call.argv[-2])
            assert path.stat().st_mode & 0o400
            assert path.read_text() == "saved answer"
        return result

    cli.answer = mode_io
    row, = suite.run()["results"]
    assert row["reward"] == 0
    receipt = Path(row["output_dir"]) / "submission.json"
    assert load_artifact("task_journal", receipt)["data"]["modes"] == {"answer.txt": 0}
    evidence = regrade(receipt, task, receipt.parent / "regrade", runner=cli)
    assert evidence["data"]["result"]["reward"] == 0
    copied = next(i for i, a in enumerate(cli.args) if a[0] == "cp" and a[-1].endswith(":/app/answer.txt"))
    assert cli.args[copied + 1][-4:] == ["chmod", "--", "000", "/app/answer.txt"]
    assert len(cli.solver_calls()) == 1


@pytest.mark.parametrize("phase", ["solve", "verify", "recover"])
def test_resumable_task_timeouts_score_zero_without_rerunning_the_solver(claude_resume, phase):
    suite, cli, submission_io = claude_resume
    verify_command = suite.tasks[0].verifier_step.command
    verification_calls = 0

    def timed_out(call):
        nonlocal verification_calls
        if phase == "solve" and DockerCLI.is_solver(call.argv):
            return reply(timed_out=True)
        if call.argv[-1] == verify_command:
            verification_calls += 1
            if phase == "recover" and verification_calls == 1:
                return reply(returncode=1)
            return reply(timed_out=True)
        return submission_io(call)

    cli.answer = timed_out
    if phase == "recover":
        interrupted, = suite.run()["results"]
        assert interrupted["reward"] is None

    run = suite.run()
    row, = run["results"]
    summary = run["summary"]["per_harness"]["docker-claude"]
    assert row["returncode"] == 124
    assert row["reward"] == summary["pass_rate"] == 0
    assert "error" not in row["metrics"]
    assert suite.run()["results"] == [row]
    assert len(cli.solver_calls()) == 1
    if phase in {"verify", "recover"}:
        assert (Path(row["output_dir"]) / "submission.json").is_file()
        assert row["metrics"]["cost_usd"] == .0731
        assert verification_calls == (2 if phase == "recover" else 1)
    if phase == "recover":
        assert Path(row["metrics"]["regrade_receipt"]).is_file()


def _cleanup_timeout(call):
    if call.argv[-3:] == ("rm", "-rf", container_agent.FILES_DIR):
        return reply(timed_out=True)
    return None


def test_resumable_docker_cleanup_timeout_leaves_a_retryable_error(claude_resume):
    suite, cli, submission_io = claude_resume
    cli.answer = lambda call: _cleanup_timeout(call) or submission_io(call)
    cli.solver = lambda call: reply(timed_out=True)

    run = suite.run()
    row, = run["results"]
    summary = run["summary"]["per_harness"]["docker-claude"]
    assert row["returncode"] == 124
    assert row["reward"] is None
    assert "error" in row["metrics"]
    assert summary["errored"] == 1
    suite.run()
    assert len(cli.solver_calls()) == 2


def test_docker_cleanup_timeout_does_not_mask_interrupt(claude_resume):
    suite, cli, submission_io = claude_resume
    cli.answer = lambda call: _cleanup_timeout(call) or submission_io(call)

    def interrupt(call):
        raise KeyboardInterrupt

    cli.solver = interrupt
    with pytest.raises(KeyboardInterrupt):
        suite.run()


def test_regrade_grades_an_absent_submission_file_not_the_image_copy(suite):
    task = suite.tasks[0]
    journal = TaskJournal.open(suite)
    identity = journal.identity(task.name, "docker-oracle", 1)
    attempt = journal.start(identity)

    def deleted(argv, log, **kw):
        return reply(returncode=42 if argv[-1] == "/app/answer.txt" else 0)

    capture_submission(task, "container", attempt, identity, deleted, None, {})

    def image(call):
        if call.argv[1:3] == ("image", "inspect"):
            return reply(json.dumps({"id": task.docker_image}))
        return None

    docker = DockerCLI(reward="0", answer=image)
    regrade(attempt / "submission.json", task, attempt / "regrade", runner=docker)
    rm = next(i for i, a in enumerate(docker.args) if a[-4:] == ["rm", "-f", "--", "/app/answer.txt"])
    verifier = next(i for i, a in enumerate(docker.args) if a[0] == "exec" and any("test.sh" in x for x in a))
    assert rm < verifier
    assert not [a for a in docker.args if a[0] == "cp" and a[-1].endswith(":/app/answer.txt")]
