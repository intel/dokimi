# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`dokimi agent run` takes `--max-usd`, `--max-calls` and `--dry-run` (#1997, the paid-leaf contract of #94 J14)."""

from __future__ import annotations

import argparse
import contextlib
import json
import sys

import pytest

from dokimi import cli, process
from dokimi.agent_run import adapters, runner
from dokimi.agent_run.scoring import PROCESS_POINTS
from dokimi.artifacts import load_artifact
from dokimi.files import InputError


def _done(argv, *records):
    return process.Completed(tuple(map(str, argv)), 0, "\n".join(json.dumps(r) for r in records).encode(), b"")


@pytest.fixture(autouse=True)
def _offline_sessions(monkeypatch):
    monkeypatch.setattr(adapters, "_WINDOWS", False)
    monkeypatch.setenv("LITELLM_KEY", "test-route-credential")

    def verified(tasks, mode, **kwargs):
        return {"mode": mode, "tasks": [{"task": t.name, "status": "PASS",
                                         "task_digest": runner.task_control_digest(t.path)} for t in tasks]}

    monkeypatch.setattr(runner, "check_controls", verified)


class Agents:
    """A fake process runner: each claude session costs ``cost`` (None: no price) and each checker passes."""

    def __init__(self, cost=0.1, timeout=False, correct=True):
        self.cost = cost
        self.timeout = timeout
        self.correct = correct
        self.sessions = 0

    def __call__(self, argv, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            return _done(argv)
        if argv[0] in {"claude", "codex"}:
            self.sessions += 1
            if self.timeout:  # killed at its time limit before it printed a turn or a cost
                return process.Completed(tuple(map(str, argv)), process.TIMEOUT_RC, b"", b"", timed_out=True)
            result = {"type": "result", "result": "DONE", "num_turns": 1}
            return _done(argv, {**result, "total_cost_usd": self.cost} if self.cost is not None else result)
        return _done(argv, {"correct": self.correct, "integrity": True, "no_hallucination": True, "process": PROCESS_POINTS})


def _task(path):
    path.mkdir()
    (path / "instruction.md").write_text("Run a fit", encoding="utf-8")
    (path / "task.toml").write_text(
        '[metadata]\nusage_group = "Core"\n[verifier]\nhost_command = ["{python}", "{task_path}/checker.py"]\n',
        encoding="utf-8")
    return path


def _helper(path):
    (path / "workspace").mkdir(parents=True)
    (path / "workspace" / "NOTE.md").write_text("helper", encoding="utf-8")
    return path


def _agent_run(monkeypatch, capsys, tmp_path, fake, *extra, agent="claude-code=m"):
    make_run = runner.Run
    monkeypatch.setattr(runner, "Run", lambda *args, **kwargs: make_run(*args, runner=fake, **kwargs))
    out = tmp_path / "runs"
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(_task(tmp_path / "task")), "--agent",
                                     agent, "--out-dir", str(out), "--json", *extra])
    try:
        cli.main()
        code = 0
    except SystemExit as exc:
        code = exc.code
    text = capsys.readouterr().out
    return code, json.loads(text) if text.strip() else None, out


def test_max_usd_stops_before_the_next_session_and_keeps_the_finished_ones(tmp_path, monkeypatch, capsys):
    fake = Agents(cost=0.1)
    code, doc, out = _agent_run(monkeypatch, capsys, tmp_path, fake, "--reps", "5", "--max-usd", "0.2")
    assert code == 3
    saved = json.loads((out / "agent-run.json").read_text(encoding="utf-8"))
    assert fake.sessions == 2  # $0.20 is the cap: a third session would pass it
    assert len(saved["sessions"]) == 2 and (out / "session-00002" / "session.json").is_file()
    assert not (out / "session-00003").exists()
    assert saved["partial"] == {"reason": "spend_cap", "message": saved["partial"]["message"],
                                "sessions_done": 2, "sessions_planned": 5}
    assert saved["usage"] == [] and "spend cap reached" in saved["partial"]["message"]
    assert doc["status"] == "budget_stopped" and doc["data"] == saved
    assert doc["limits"][0]["code"] == "max_usd" and doc["artifacts"] == {"out": str(out / "agent-run.json")}
    assert (doc["cost"]["cap_usd"], doc["cost"]["spent_usd"], doc["cost"]["calls"]) == (0.2, 0.2, 2)


def test_max_calls_counts_sessions(tmp_path, monkeypatch, capsys):
    fake = Agents()
    code, doc, out = _agent_run(monkeypatch, capsys, tmp_path, fake, "--reps", "5", "--max-calls", "2")
    assert code == 3
    saved = json.loads((out / "agent-run.json").read_text(encoding="utf-8"))
    assert fake.sessions == 2 and len(saved["sessions"]) == 2
    assert saved["partial"]["reason"] == "call_cap" and saved["partial"]["sessions_planned"] == 5
    assert doc["status"] == "budget_stopped" and doc["limits"][0]["code"] == "max_calls"
    assert doc["cost"]["cap_usd"] is None and doc["cost"]["calls"] == 2


def test_a_finished_session_with_no_cost_stops_a_max_usd_run(tmp_path, monkeypatch, capsys):
    fake = Agents(cost=None)
    code, doc, out = _agent_run(monkeypatch, capsys, tmp_path, fake, "--reps", "3", "--max-usd", "5")
    assert code == 3
    saved = json.loads((out / "agent-run.json").read_text(encoding="utf-8"))
    assert fake.sessions == 1 and len(saved["sessions"]) == 1
    assert saved["partial"]["reason"] == "no_price" and "--max-calls" in saved["partial"]["message"]
    assert doc["limits"][0]["code"] == "max_usd" and doc["cost"]["priced"] is False


def test_an_unpriced_last_session_keeps_the_scores_and_signals_the_unknown_spend(tmp_path, monkeypatch, capsys):
    fake = Agents(cost=None)
    code, doc, out = _agent_run(monkeypatch, capsys, tmp_path, fake, "--reps", "1", "--max-usd", "5")
    saved = json.loads((out / "agent-run.json").read_text(encoding="utf-8"))
    assert code == 3 and fake.sessions == 1
    assert "partial" not in saved and saved["usage"]  # every session finished: the measurement is whole
    assert load_artifact("agent_run", out / "agent-run.json")["usage"] == saved["usage"]
    assert doc["status"] == "budget_stopped" and doc["cost"]["priced"] is False
    assert [limit["code"] for limit in doc["limits"]] == ["max_usd"] and "unknown" in doc["limits"][0]["text"]


def test_an_unpriced_last_session_says_the_spend_is_unknown_for_a_person(tmp_path, monkeypatch, capsys):
    make_run = runner.Run
    monkeypatch.setattr(runner, "Run", lambda *args, **kwargs: make_run(*args, runner=Agents(cost=None), **kwargs))
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(_task(tmp_path / "task")), "--agent",
                                     "claude-code=m", "--reps", "1", "--max-usd", "5", "--out-dir", str(tmp_path / "runs")])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    text = capsys.readouterr()
    assert stop.value.code == 3 and "Spend unknown: all 1 sessions finished, but one used a model" in text.err
    assert "claude-code=m (base) Usage" in text.out  # the score is printed, not withheld


def test_a_run_that_scored_its_helper_prints_the_helper_effect_for_a_person(tmp_path, monkeypatch, capsys):
    make_run = runner.Run
    monkeypatch.setattr(runner, "Run", lambda *args, **kwargs: make_run(*args, runner=Agents(), **kwargs))
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(_task(tmp_path / "task")), "--agent",
                                     "claude-code=m", "--reps", "1", "--arms", "base,assets", "--helper",
                                     f"h={_helper(tmp_path / 'helper')}", "--max-usd", "5", "--out-dir", str(tmp_path / "runs")])
    with contextlib.suppress(SystemExit):  # the exit code is the helper gate's, not this test's
        cli.main()
    saved = json.loads((tmp_path / "runs" / "agent-run.json").read_text(encoding="utf-8"))
    assert "partial" not in saved and f"Helper effect {saved['helpers']['status']}" in capsys.readouterr().out


def test_a_stopped_run_with_a_failed_session_keeps_the_limit_in_its_document(tmp_path, monkeypatch, capsys):
    code, doc, out = _agent_run(monkeypatch, capsys, tmp_path, Agents(correct=False), "--reps", "3", "--max-calls", "2")
    saved = json.loads((out / "agent-run.json").read_text(encoding="utf-8"))
    assert code == 1 and doc["status"] == "partial" and saved["partial"]["reason"] == "call_cap"
    assert doc["limits"] == [{"code": "max_calls", "text": saved["partial"]["message"]}]


def test_a_harbor_session_that_used_a_model_and_reported_no_cost_stops_a_max_usd_run():
    from dokimi.commands.agent_run import _spend_stop

    row = {"agent": "codex", "cost_usd": None, "turns": 3, "model_activity": True, "agent_timeout": False}
    stop = _spend_stop(5.0, None)([row])
    assert stop is not None and stop[0] == "no_price"


@pytest.mark.parametrize("cap", [["--max-usd", "0.2"], ["--max-calls", "2"]])
def test_a_last_session_that_reaches_a_cap_is_still_a_whole_run(tmp_path, monkeypatch, capsys, cap):
    code, doc, out = _agent_run(monkeypatch, capsys, tmp_path, Agents(cost=0.1), "--reps", "2", *cap)
    saved = json.loads((out / "agent-run.json").read_text(encoding="utf-8"))
    assert code == 0 and "partial" not in saved and saved["usage"] and doc["status"] == "complete"


def test_a_timed_out_session_with_no_cost_stops_a_max_usd_run(tmp_path, monkeypatch, capsys):
    fake = Agents(timeout=True)
    code, doc, out = _agent_run(monkeypatch, capsys, tmp_path, fake, "--reps", "3", "--max-usd", "5")
    saved = json.loads((out / "agent-run.json").read_text(encoding="utf-8"))
    assert code == 3 and fake.sessions == 1
    assert saved["partial"]["reason"] == "no_price" and saved["partial"]["sessions_done"] == 1


def test_a_stopped_run_says_so_for_a_person(tmp_path, monkeypatch, capsys):
    make_run = runner.Run
    monkeypatch.setattr(runner, "Run", lambda *args, **kwargs: make_run(*args, runner=Agents(), **kwargs))
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(_task(tmp_path / "task")), "--agent",
                                     "claude-code=m", "--reps", "3", "--max-calls", "1", "--out-dir", str(tmp_path / "runs")])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    text = capsys.readouterr()
    assert stop.value.code == 3
    assert ("Stopped: session cap reached: 1 of 1 sessions made. Raise --max-calls, or run fewer sessions "
            "(a lower --reps, fewer --agent or tasks) (1 of 3 sessions finished; usage and helper effect are not "
            "scored)") in text.err
    assert f"Evidence written to {tmp_path / 'runs' / 'agent-run.json'}" in text.out


def test_a_replay_with_no_out_prints_its_usage_and_names_no_evidence_file(tmp_path, monkeypatch, capsys):
    r2 = tmp_path / "axpilot" / "r2"
    r2.mkdir(parents=True)
    (r2 / "tasks.json").write_text(json.dumps({"skx-fit": {"group": "Core"}}))
    (r2 / "scored2.json").write_text(json.dumps([{"task": "skx-fit", "agent": "claude", "arm": "base", "pts": 85, "wall": 1,
                                                  "cost": 0.02, "tok": 17, "ok_c": True, "ok_i": True, "run": "run2"}]))
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "replay", str(tmp_path), "--profile", "sklearnex"])
    cli.main()
    text = capsys.readouterr().out
    assert "Usage " in text and "Evidence written" not in text


def test_a_run_with_no_cap_asks_nothing_before_a_session(tmp_path, monkeypatch, capsys):
    fake = Agents(cost=None)
    code, doc, out = _agent_run(monkeypatch, capsys, tmp_path, fake, "--reps", "2")
    saved = json.loads((out / "agent-run.json").read_text(encoding="utf-8"))
    assert code == 0 and fake.sessions == 2 and "partial" not in saved  # unpriced sessions are no stop without --max-usd


def test_a_stopped_run_scores_no_usage_and_no_helper_effect(tmp_path, monkeypatch, capsys):
    helper = _helper(tmp_path / "helper")
    code, doc, out = _agent_run(monkeypatch, capsys, tmp_path, Agents(), "--arms", "base,assets",
                                "--helper", f"h={helper}", "--reps", "1", "--max-calls", "1")
    assert code == 3
    saved = json.loads((out / "agent-run.json").read_text(encoding="utf-8"))
    assert [row["arm"] for row in saved["sessions"]] == ["base"]
    assert saved["usage"] == [] and "helpers" not in saved and saved["partial"]["sessions_planned"] == 2


def test_a_run_under_a_cap_it_does_not_reach_is_whole(tmp_path, monkeypatch, capsys):
    fake = Agents(cost=0.1)
    code, doc, out = _agent_run(monkeypatch, capsys, tmp_path, fake, "--reps", "2", "--max-usd", "5", "--max-calls", "9")
    assert code == 0
    saved = json.loads((out / "agent-run.json").read_text(encoding="utf-8"))
    assert "partial" not in saved and len(saved["sessions"]) == 2 and saved["usage"]
    assert doc["status"] == "complete" and doc["limits"] == []
    assert (doc["cost"]["cap_usd"], doc["cost"]["remaining_usd"]) == (5.0, 4.8)


def test_max_usd_is_refused_before_any_session_on_an_agent_that_reports_no_price(tmp_path, monkeypatch, capsys):
    fake = Agents()
    code, doc, out = _agent_run(monkeypatch, capsys, tmp_path, fake, "--max-usd", "5", agent="codex=m")
    assert code == 2 and fake.sessions == 0 and not out.exists()
    assert "codex" in doc["error"]["message"] and "--max-calls" in doc["error"]["message"]


def test_dry_run_prints_the_planned_sessions_and_starts_nothing(tmp_path, monkeypatch, capsys):
    def no_controls(*args, **kwargs):
        pytest.fail("a dry run must not run the controls: they may start containers")

    monkeypatch.setattr(runner, "check_controls", no_controls)
    fake = Agents()
    helper = _helper(tmp_path / "helper")
    code, doc, out = _agent_run(monkeypatch, capsys, tmp_path, fake, "--reps", "2", "--arms", "base,assets",
                                "--helper", f"h={helper}", "--agent", "claude-code=n", "--dry-run", "--max-usd", "3")
    data = doc["data"]
    assert code == 0 and fake.sessions == 0 and not out.exists()
    assert data["sessions"] == 1 * 2 * 2 * 2 and data["arms"] == ["base", "h"] and data["repeats"] == 2
    assert data["agents"] == ["claude-code=m", "claude-code=n"] and data["controls"] == {"mode": "host", "tasks": ["task"]}
    assert doc["cost"]["cap_usd"] == 3.0 and doc["cost"]["calls"] == 0 and doc["status"] == "complete"


def test_dry_run_prints_a_line_for_a_person(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(_task(tmp_path / "task")), "--agent",
                                     "claude-code=m", "--reps", "3", "--out-dir", str(tmp_path / "runs"), "--dry-run"])
    cli.main()
    assert "Planned sessions: 3 = 1 tasks x 1 agents x 3 repeats x 1 arms (base)" in capsys.readouterr().out
    assert not (tmp_path / "runs").exists()


def test_dry_run_still_refuses_what_a_real_run_refuses(tmp_path, monkeypatch, capsys):
    task = _task(tmp_path / "task")
    (task / "task.toml").write_text('[metadata]\nusage_group = "Nope"\n', encoding="utf-8")
    existing = tmp_path / "exists"
    existing.mkdir()
    for out in (tmp_path / "bad-out", existing):
        monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(task), "--agent", "claude-code=m",
                                         "--out-dir", str(out), "--dry-run", "--json"])
        with pytest.raises(SystemExit) as stop:
            cli.main()
        assert stop.value.code == 2 and json.loads(capsys.readouterr().out)["error"]["code"] == "input"
        assert not (tmp_path / "bad-out").exists()
    assert list(existing.iterdir()) == []


def test_dry_run_refuses_an_existing_out_dir_of_a_valid_task(tmp_path, monkeypatch, capsys):
    existing = tmp_path / "exists"
    existing.mkdir()
    (existing / "notes.txt").write_text("mine", encoding="utf-8")  # an empty directory is a run's to take
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(_task(tmp_path / "task")), "--agent",
                                     "claude-code=m", "--out-dir", str(existing), "--dry-run", "--json"])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    assert stop.value.code == 2 and "already exists" in json.loads(capsys.readouterr().out)["error"]["message"]


def test_dry_run_without_tasks_is_a_usage_error(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--agent", "claude-code=m", "--out-dir",
                                     str(tmp_path / "runs"), "--dry-run"])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    assert stop.value.code == 2 and not (tmp_path / "runs").exists()


@pytest.mark.parametrize("flag", [["--max-usd", "0"], ["--max-usd", "-1"], ["--max-usd", "nan"], ["--max-calls", "0"]])
def test_a_cap_that_is_not_positive_is_a_usage_error(tmp_path, monkeypatch, flag):
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(_task(tmp_path / "task")), "--agent",
                                     "claude-code=m", "--out-dir", str(tmp_path / "runs"), *flag])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    assert stop.value.code == 2 and not (tmp_path / "runs").exists()


@pytest.mark.parametrize(("harness", "code", "metrics"), [
    ("terminal-bench:claude-code", 124, {"timed_out": True}),
    ("docker-claude", 1, {"solver_timeout": "killed after 60s, no result event"}),
    ("docker-claude", 124, {}),
])
def test_a_timed_out_container_session_with_no_usage_stops_a_max_usd_run(tmp_path, harness, code, metrics):
    from dokimi.agent_run.container import container_evidence
    from dokimi.commands.agent_run import _spend_stop
    from dokimi.harnesses.models import HarnessResult

    row = container_evidence(HarnessResult(harness, "task", [], code, 12, None, False, metrics=metrics), tmp_path, tmp_path, [])
    assert row["agent_timeout"] is True and row["cost_usd"] is None and not row["model_activity"]
    assert _spend_stop(5.0, None)([row])[0] == "no_price"


def test_a_timeout_with_no_usage_after_a_priced_session_leaves_the_cost_unpriced_with_no_remainder():
    from dokimi.commands.agent_run import _cost_under_cap

    args = argparse.Namespace(max_usd=5.0)
    priced = {"cost_usd": 0.1, "turns": 1, "agent_timeout": False}
    killed = {"cost_usd": None, "turns": 0, "agent_timeout": True}
    assert _cost_under_cap(args, [priced])["priced"] is True
    cost = _cost_under_cap(args, [priced, killed])
    assert cost["priced"] is False and cost["remaining_usd"] is None and cost["spent_usd"] == 0.1


def test_a_container_session_that_did_not_time_out_and_made_no_call_does_not_stop_a_max_usd_run(tmp_path):
    from dokimi.agent_run.container import container_evidence
    from dokimi.commands.agent_run import _spend_stop
    from dokimi.harnesses.models import HarnessResult

    row = container_evidence(HarnessResult("terminal-bench:claude-code", "task", [], 1, 1, None, False), tmp_path, tmp_path, [])
    assert row["agent_timeout"] is False
    assert _spend_stop(5.0, None)([row]) is None


def test_the_cap_is_compared_with_the_unrounded_spend():
    from dokimi.commands.agent_run import _live_cost, _spend_stop

    rows = [{"cost_usd": 0.1000004, "turns": 1}]
    assert _live_cost(rows)["spent_usd"] == 0.1  # what the document shows is rounded to 6 places
    stop = _spend_stop(0.1000002, None)(rows)  # the spend is over this cap, though its rounding is under
    assert stop is not None and stop[0] == "spend_cap"
    assert _spend_stop(0.1000005, None)(rows) is None


def test_a_stopped_run_is_not_a_finished_one_for_the_loaders(tmp_path, monkeypatch, capsys):
    _, _, out = _agent_run(monkeypatch, capsys, tmp_path, Agents(), "--max-calls", "1")
    with pytest.raises(InputError, match="partial agent_run artifact"):
        load_artifact("agent_run", out / "agent-run.json")
