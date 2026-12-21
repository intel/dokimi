# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``--json`` on two more paid leaves (#94 F2 slice 3): ``repo skill-reach`` and ``tasks run``. The dry-run plan,
the success document, a failed run (exit 1) and an input error's ``next`` each come through the CLI entry point.
Every model call and every harness run is mocked; no test spends money.

Part of #94.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from task_cli_helpers import _cli


SKILL_REACH = ["repo", "skill-reach", "--model", "m"]
TASKS_RUN = ["tasks", "run", "--tasks", "t", "--harness", "h"]


def _assert_help_next(doc: dict[str, Any], leaf: list[str], code: str = "input") -> None:
    """An input error names the leaf's own --help as its one step, and that step spends nothing."""
    assert doc["status"] == "failed" and doc["error"]["code"] == code
    assert len(doc["next"]) == 1
    step = doc["next"][0]
    assert step["argv"][-1] == "--help" and step["argv"][:-1] == ["dokimi", *leaf]
    assert step["spends"] is False and step["est_usd"] == 0


# repo skill-reach

def _skill_payload(*, errors: int = 0, cost: float | None = 0.02) -> dict[str, Any]:
    scenarios = [{"id": f"s{i}", "error": "harness exited 1" if i < errors else None, "cost_usd": cost}
                 for i in range(2)]
    return {"scenarios": scenarios, "summary": {"cost_usd": cost}}


@pytest.fixture
def skill_run(monkeypatch):
    """The run is mocked: the payload it returns, the table and the artifact path are fixed; no harness starts."""
    import dokimi.repos.skill_reach as sr

    state: dict[str, Any] = {"payload": _skill_payload(), "raise": None, "calls": 0, "preflight_costs": []}

    def fake_run(*, on_preflight_cost=None, **_kwargs):
        state["calls"] += 1
        for cost in state["preflight_costs"]:
            on_preflight_cost(cost)
        if state["raise"] is not None:
            raise state["raise"]
        return state["payload"]

    monkeypatch.setattr(sr, "run_skill_reach", fake_run)
    monkeypatch.setattr(sr, "save_skill_reach", lambda payload, out_dir: Path(out_dir) / "skill-discovery.json")
    monkeypatch.setattr(sr, "format_table", lambda payload: "TABLE")
    return state


def test_skill_reach_dry_run_json_is_the_plan_and_starts_no_run(monkeypatch, capsys, skill_run):
    code, doc = _cli(monkeypatch, capsys, *SKILL_REACH, "--dry-run", "--json")

    assert code == 0 and doc["kind"] == "repo skill-reach" and doc["status"] == "complete"
    assert doc["reason"].startswith("dry run: no model was called")
    assert doc["data"]["argv"] and doc["data"]["cases"]
    assert doc["cost"]["calls"] == 0 and doc["cost"]["cap_usd"] is None
    assert skill_run["calls"] == 0


def test_skill_reach_refused_per_cell_cap_json_names_its_help(monkeypatch, capsys, skill_run):
    """A harness with no spend-cap flag refuses --max-usd-per-cell before any run: the refusal is an input error."""
    code, doc = _cli(monkeypatch, capsys, *SKILL_REACH, "--harness", "codex", "--max-usd-per-cell", "0.05",
                     "--json")

    assert code == 2
    assert "no spend-cap flag" in doc["error"]["message"]
    _assert_help_next(doc, ["repo", "skill-reach"])
    assert skill_run["calls"] == 0


def test_skill_reach_run_json_is_the_payload_under_data(monkeypatch, capsys, skill_run):
    code, doc = _cli(monkeypatch, capsys, *SKILL_REACH, "--json")

    assert code == 0 and doc["status"] == "complete" and doc["error"] is None
    assert doc["data"]["schema_version"] == "skill_discovery.v1"
    assert doc["cost"]["spent_usd"] == pytest.approx(0.02) and doc["cost"]["calls"] == 2
    assert doc["artifacts"]["out"].endswith("skill-discovery.json")


def test_skill_reach_a_scenario_error_json_exits_1_with_the_payload(monkeypatch, capsys, skill_run):
    skill_run["payload"] = _skill_payload(errors=1)
    code, doc = _cli(monkeypatch, capsys, *SKILL_REACH, "--json")

    assert code == 1 and doc["status"] == "failed"
    assert doc["reason"] == "1 scenario(s) errored"
    assert len(doc["data"]["scenarios"]) == 2


def test_skill_reach_a_failed_run_json_exits_1_with_the_reason(monkeypatch, capsys, skill_run):
    from dokimi.repos.skill_reach import SkillReachError

    skill_run["raise"] = SkillReachError("the work dir vanished")
    code, doc = _cli(monkeypatch, capsys, *SKILL_REACH, "--json")

    assert code == 1 and doc["status"] == "failed" and doc["reason"] == "the work dir vanished"
    assert doc["data"] is None and doc["cost"]["priced"] is None


def test_skill_reach_a_sign_in_refused_before_any_call_json_is_no_credentials(monkeypatch, capsys, skill_run):
    from dokimi.repos.sign_in import NotSignedIn

    skill_run["raise"] = NotSignedIn("authentication required")  # no preflight call was made
    code, doc = _cli(monkeypatch, capsys, *SKILL_REACH, "--json")

    assert code == 2 and doc["error"]["message"] == "authentication required"
    _assert_help_next(doc, ["repo", "skill-reach"], code="no_credentials")
    assert doc["cost"]["calls"] == 0 and doc["cost"]["spent_usd"] == 0.0


@pytest.mark.parametrize("preflight_cost", [0.03, None])
def test_skill_reach_rejected_sign_in_json_keeps_the_preflight_cost(monkeypatch, capsys, skill_run, preflight_cost):
    from dokimi.repos.sign_in import NotSignedIn

    skill_run["preflight_costs"] = [preflight_cost]
    skill_run["raise"] = NotSignedIn("authentication required")
    code, doc = _cli(monkeypatch, capsys, *SKILL_REACH, "--json")

    assert code == 2 and doc["error"]["message"] == "authentication required"
    _assert_help_next(doc, ["repo", "skill-reach"], code="no_credentials")
    assert doc["cost"]["calls"] == 1
    assert doc["cost"]["spent_usd"] == pytest.approx(preflight_cost or 0.0)
    assert doc["cost"]["priced"] is (preflight_cost is not None)


def test_skill_reach_write_failure_json_keeps_the_completed_run(monkeypatch, capsys, tmp_path, skill_run):
    from dokimi.repos import skill_reach

    target = tmp_path / "skill-discovery.json"
    target.mkdir()

    def save(payload, out_dir):
        path = out_dir / target.name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    monkeypatch.setattr(skill_reach, "save_skill_reach", save)
    code, doc = _cli(monkeypatch, capsys, *SKILL_REACH, "--out-dir", str(tmp_path), "--json")

    assert code == 1 and doc["status"] == "failed"
    assert str(target) in doc["reason"]
    from dokimi.artifacts import stamp

    assert doc["data"] == stamp("skill_discovery", skill_run["payload"])
    assert doc["cost"]["spent_usd"] == pytest.approx(0.02) and doc["cost"]["calls"] == 2
    assert doc["artifacts"] is None


def test_skill_reach_an_unpriced_run_json_leaves_the_spend_unknown(monkeypatch, capsys, skill_run):
    skill_run["payload"] = _skill_payload(cost=None)
    code, doc = _cli(monkeypatch, capsys, *SKILL_REACH, "--json")

    assert code == 0 and doc["cost"]["priced"] is False and doc["cost"]["calls"] == 2


def test_skill_reach_json_keeps_the_priced_subtotal_on_timeout(monkeypatch, capsys, skill_run):
    payload = _skill_payload(cost=None)
    payload["scenarios"][0]["cost_usd"] = 0.02
    payload["scenarios"][1]["error"] = "timed out"
    skill_run["payload"] = payload
    code, doc = _cli(monkeypatch, capsys, *SKILL_REACH, "--json")

    assert code == 1 and doc["cost"]["calls"] == 2
    assert doc["cost"]["spent_usd"] == pytest.approx(0.02) and doc["cost"]["priced"] is False


@pytest.mark.parametrize(("mode", "cost", "priced"), [("ok", 0.003, True), ("preflight-nocost", 0.0, False)])
def test_cli_json_keeps_preflight_pricing_when_trace_directory_creation_fails(
        tmp_path, monkeypatch, capsys, mode, cost, priced):
    from tests.test_skill_reach import _profile

    profile = _profile(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    real_mkdir = Path.mkdir

    def mkdir(path, *args, **kwargs):
        if path == out / "skill-traces":
            raise PermissionError("trace directory creation refused")
        return real_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", mkdir)
    monkeypatch.setenv("FAKE_MODE", mode)
    monkeypatch.setenv("DOKIMI_NO_PREFLIGHT", "0")
    code, doc = _cli(monkeypatch, capsys, *SKILL_REACH, "--harness", str(profile), "--out-dir", str(out),
                     "--work-dir", str(tmp_path), "--only", "project-client", "--json")
    assert code == 1
    assert doc["status"] == "failed" and doc["data"] is None
    assert doc["reason"] == "trace directory creation refused"
    assert doc["cost"]["calls"] == 1 and doc["cost"]["priced"] is priced
    assert doc["cost"]["spent_usd"] == pytest.approx(cost)


# tasks run

def _task_output(*, results: list[dict[str, Any]], cost: float | None) -> dict[str, Any]:
    return {
        "tasks": [{"name": "t"}], "harnesses": ["h"], "repeats": 1, "results": results,
        "summary": {"per_harness": {"h": {"n": 1, "scored": 1, "passed": 1, "pass_rate": 1.0,
                                          "operation_count": 0, "elapsed_sec": 0.0,
                                          "cost": {"total_cost_usd": cost,
                                                   "cost_known_n": 0 if cost is None else 1}}},
                    "comparisons": {}},
    }


@pytest.fixture
def tasks_run(monkeypatch):
    """The suite runner and the artifact writer are mocked: the output the run returns is set per test."""
    import dokimi.artifacts as artifacts
    import dokimi.commands.tasks as tasks_cmd
    import dokimi.harnesses as harnesses
    import dokimi.report.task_runs_report as report

    state: dict[str, Any] = {"output": None, "calls": 0, "raise": None}

    class FakeRunner:
        def __init__(self, **_kwargs):
            pass

        def validate_harnesses(self):
            pass

        def run(self):
            state["calls"] += 1
            if state["raise"] is not None:
                raise state["raise"]
            return state["output"]

    def fake_save(kind, payload, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(payload), encoding="utf-8")

    monkeypatch.setattr(harnesses, "TaskSuiteRunner", FakeRunner)
    monkeypatch.setattr(artifacts, "save_artifact", fake_save)
    monkeypatch.setattr(report, "render_task_runs_report", lambda output: "# report\n")
    monkeypatch.setattr(tasks_cmd, "_select_tasks", lambda args: [])
    return state


def _task_argv(tmp_path: Path, *extra: str) -> list[str]:
    # no --out-dir: the fake runner writes no cells, and --out is the artifact itself, not a run directory's copy
    return [*TASKS_RUN, "--out", str(tmp_path / "task_runs.json"),
            "--out-md", str(tmp_path / "report.md"), "--json", *extra]


def test_tasks_run_dry_run_json_is_the_plan_and_calls_no_harness(monkeypatch, capsys, tmp_path, tasks_run):
    tasks_run["output"] = _task_output(
        results=[{"task": "t", "harness": "h", "repeat": 1, "reward": None, "metrics": {"dry_run": True}}],
        cost=None)
    code, doc = _cli(monkeypatch, capsys, *_task_argv(tmp_path, "--dry-run"))

    assert code == 0 and doc["kind"] == "tasks run" and doc["status"] == "complete"
    assert doc["reason"].startswith("dry run: no model was called")
    assert doc["data"]["results"][0]["metrics"]["dry_run"] is True
    assert doc["cost"]["calls"] == 0
    assert doc["artifacts"]["task_runs"].endswith("task_runs.json")


def test_tasks_run_json_is_the_run_output_with_its_cost(monkeypatch, capsys, tmp_path, tasks_run):
    tasks_run["output"] = _task_output(
        results=[{"task": "t", "harness": "h", "repeat": 1, "reward": 1.0, "metrics": {}}], cost=0.5)
    code, doc = _cli(monkeypatch, capsys, *_task_argv(tmp_path))

    assert code == 0 and doc["status"] == "complete" and doc["error"] is None
    assert doc["data"]["summary"]["per_harness"]["h"]["passed"] == 1
    assert doc["cost"]["spent_usd"] == pytest.approx(0.5) and doc["cost"]["calls"] == 1
    assert doc["artifacts"]["report"].endswith("report.md")


def test_tasks_run_an_unpriced_harness_json_leaves_the_spend_unknown(monkeypatch, capsys, tmp_path, tasks_run):
    tasks_run["output"] = _task_output(
        results=[{"task": "t", "harness": "h", "repeat": 1, "reward": 1.0, "metrics": {}}], cost=None)
    code, doc = _cli(monkeypatch, capsys, *_task_argv(tmp_path))

    assert code == 0
    assert doc["cost"]["spent_usd"] == 0.0 and doc["cost"]["priced"] is False


def test_tasks_run_a_partly_priced_run_json_sums_the_known_spend_and_says_unpriced(
        monkeypatch, capsys, tmp_path, tasks_run):
    output = _task_output(results=[{"task": "t", "harness": "h", "repeat": 1, "reward": 1.0, "metrics": {}}],
                          cost=0.5)
    output["harnesses"].append("g")
    output["results"].append({"task": "t", "harness": "g", "repeat": 1, "reward": 1.0, "metrics": {}})
    output["summary"]["per_harness"]["g"] = {"n": 1, "scored": 1, "passed": 1, "pass_rate": 1.0,
                                             "operation_count": 0, "elapsed_sec": 0.0,
                                             "cost": {"total_cost_usd": None, "cost_known_n": 0}}
    tasks_run["output"] = output
    code, doc = _cli(monkeypatch, capsys, *_task_argv(tmp_path))

    assert code == 0 and doc["cost"]["spent_usd"] == pytest.approx(0.5) and doc["cost"]["priced"] is False


def test_tasks_run_json_reports_known_subtotal_from_a_partial_receipt(monkeypatch, capsys, tmp_path, tasks_run):
    from dokimi.harnesses.runner import summarize_task_results

    rows = [{
        "task": "t", "harness": "docker-claude", "repeat": 1, "reward": 1.0, "passed": True,
        "metrics": {"cost_coverage": {"scope": "steps", "status": "partial", "known_subtotal_usd": 0.3}},
    }]
    output = _task_output(results=rows, cost=None)
    output.update(harnesses=["docker-claude"], summary=summarize_task_results(rows))
    tasks_run["output"] = output
    argv = _task_argv(tmp_path)
    argv[argv.index("--harness") + 1] = "docker-claude"
    code, doc = _cli(monkeypatch, capsys, *argv)

    assert code == 0
    assert doc["cost"]["calls"] == 1
    assert doc["cost"]["spent_usd"] == pytest.approx(0.3)
    assert doc["cost"]["priced"] is False


@pytest.mark.parametrize(("model_harness", "override", "calls", "spend", "priced"), [
    (False, False, 0, 0.0, None),
    (True, False, 1, 0.5, True),
    (False, True, 7, 0.5, False),
])
def test_tasks_run_cost_excludes_built_in_controls(
        monkeypatch, capsys, tmp_path, tasks_run, model_harness, override, calls, spend, priced):
    harnesses = ["docker-oracle", "docker-null", "docker-probe", "docker-probe-host:/fixture",
                 "terminal-bench:oracle", "benchflow:oracle", "benchflow-skill:oracle:/fixture"]
    if model_harness:
        harnesses.append("docker-claude")
    results = [
        {"task": "t", "harness": harness, "repeat": 1, "reward": 1.0, "passed": True, "metrics": {}}
        for harness in harnesses
    ]
    results[1].update(reward=0.0, passed=False, metrics={"null_check": "null_fail"})
    output = _task_output(results=results, cost=None)
    output["harnesses"] = harnesses
    unpriced = output["summary"]["per_harness"]["h"]
    priced_row = {**unpriced, "cost": {"total_cost_usd": 0.5, "cost_known_n": 1}}
    output["summary"]["per_harness"] = dict.fromkeys(harnesses, unpriced)
    if model_harness or override:
        output["summary"]["per_harness"]["docker-claude" if model_harness else "docker-oracle"] = priced_row
    tasks_run["output"] = output
    argv = _task_argv(tmp_path)
    argv[argv.index("--harness") + 1] = ",".join(harnesses)
    if override:
        argv.extend(["--command-template", "run {task}"])
    code, doc = _cli(monkeypatch, capsys, *argv)

    assert code == 0
    assert doc["cost"]["calls"] == calls and doc["cost"]["priced"] is priced
    assert doc["cost"]["spent_usd"] == pytest.approx(spend)


def test_tasks_run_an_incomplete_run_json_exits_1_with_its_output(monkeypatch, capsys, tmp_path, tasks_run):
    tasks_run["output"] = _task_output(results=[], cost=0.0)  # the planned cell never ran
    code, doc = _cli(monkeypatch, capsys, *_task_argv(tmp_path))

    assert code == 1 and doc["status"] == "failed"
    assert doc["reason"].startswith("the run is incomplete")
    assert doc["data"]["results"] == []


@pytest.mark.parametrize("charge", [0.5, None])
def test_tasks_run_cost_excludes_presolve_env_refusals(monkeypatch, capsys, tmp_path, tasks_run, charge):
    from dokimi.harnesses.runner import summarize_task_results

    rows = [
        {"task": "t", "harness": "docker-claude", "repeat": 1, "reward": None, "metrics": {
            "mode": "claude", "unresolved_env": {"verifier": ["HOST_SECRET"]}, "error": "host env not forwarded"}},
        {"task": "t", "harness": "docker-claude", "repeat": 2, "reward": None, "metrics": {
            "error": "verifier crashed after solving", "cost_usd": charge}},
    ]
    output = _task_output(results=rows, cost=None)
    output.update(harnesses=["docker-claude"], repeats=2, summary=summarize_task_results(rows))
    tasks_run["output"] = output
    argv = _task_argv(tmp_path)
    argv[argv.index("--harness") + 1] = "docker-claude"
    code, doc = _cli(monkeypatch, capsys, *argv, "--reps", "2")

    assert code == 1 and doc["data"]["results"] == rows
    assert doc["cost"]["calls"] == 1 and doc["cost"]["priced"] is (charge is not None)
    assert doc["cost"]["spent_usd"] == pytest.approx(charge or 0.0)


@pytest.mark.parametrize("stage", ["build", "start", "solve"])
def test_tasks_run_cost_excludes_docker_infrastructure_before_solver(monkeypatch, capsys, tmp_path, stage):
    from dokimi import process
    from dokimi.harnesses.docker_solver import DockerSolverHarness
    from dokimi.metrics.usage import UsageRecord
    from tests.test_docker_task_md import _harbor

    _harbor(tmp_path, "refused")
    _harbor(tmp_path, "ran")
    called = []

    def ready(_self, task, *_args):
        if task.name == "refused" and stage == "build":
            raise RuntimeError("docker build failed")
        return "test-image", {}

    def start(_self, task, *_args):
        if task.name == "refused" and stage == "start":
            raise RuntimeError("docker start failed")
        return False

    def solve(_self, task, *_args):
        called.append(task.name)
        if task.name == "refused":
            raise RuntimeError("solver failed after invocation")
        return UsageRecord(cost_usd=0.5)

    monkeypatch.setattr(DockerSolverHarness, "_ready_image", ready)
    monkeypatch.setattr(DockerSolverHarness, "_open_sandbox", lambda *args: None)
    monkeypatch.setattr(DockerSolverHarness, "_start_container", start)
    monkeypatch.setattr(DockerSolverHarness, "_solve_claude", solve)
    monkeypatch.setattr(DockerSolverHarness, "_verify_phase", lambda *args: 1.0)
    monkeypatch.setattr(DockerSolverHarness, "_docker", lambda *args, **kwargs: process.Completed((), 0))
    argv = ["tasks", "run", "--tasks-root", str(tmp_path), "--tasks", "refused,ran",
            "--harness", "docker-claude", "--out-dir", str(tmp_path / "runs"), "--json"]
    code, doc = _cli(monkeypatch, capsys, *argv)

    rows = {row["task"]: row for row in doc["data"]["results"]}
    reached_solver = stage == "solve"
    assert code == 1 and set(called) == ({"refused", "ran"} if reached_solver else {"ran"})
    assert "failed" in rows["refused"]["metrics"]["error"]
    assert rows["refused"]["metrics"]["solver_started"] is reached_solver
    assert doc["cost"]["calls"] == (2 if reached_solver else 1)
    assert doc["cost"]["priced"] is not reached_solver
    assert doc["cost"]["spent_usd"] == pytest.approx(0.5)


def test_tasks_run_a_preflight_refusal_json_is_a_failed_document(monkeypatch, capsys, tmp_path, tasks_run):
    from dokimi.harnesses import PreflightError

    tasks_run["raise"] = PreflightError("Compose v2 is not installed")
    code, doc = _cli(monkeypatch, capsys, *_task_argv(tmp_path))

    assert code == 1 and doc["status"] == "failed" and doc["error"] is None
    assert "Compose v2 is not installed" in doc["reason"]


def test_tasks_run_input_error_json_names_its_help(monkeypatch, capsys, tmp_path, tasks_run):
    argv = ["tasks", "run", "--tasks", "t", "--harness", ",", "--out-dir", str(tmp_path / "runs"), "--json"]
    code, doc = _cli(monkeypatch, capsys, *argv)

    assert code == 2
    assert "No harnesses selected" in doc["error"]["message"]
    _assert_help_next(doc, ["tasks", "run"])
    assert tasks_run["calls"] == 0


@pytest.mark.parametrize("blocked", ["task_runs.json", "report.md"])
def test_tasks_run_write_error_json_keeps_output_and_saved_artifacts(monkeypatch, capsys, tmp_path, tasks_run, blocked):
    tasks_run["output"] = _task_output(
        results=[{"task": "t", "harness": "h", "repeat": 1, "reward": 1.0, "metrics": {}}], cost=0.5)
    path = tmp_path / blocked
    path.mkdir()
    code, doc = _cli(monkeypatch, capsys, *_task_argv(tmp_path))

    assert code == 2
    _assert_help_next(doc, ["tasks", "run"])
    assert str(path) in doc["error"]["message"]
    assert doc["data"] == tasks_run["output"]
    assert doc["cost"]["spent_usd"] == pytest.approx(0.5) and doc["cost"]["calls"] == 1
    artifact = tmp_path / "task_runs.json"
    if blocked == "report.md":
        assert artifact.is_file() and doc["artifacts"] == {"task_runs": str(artifact)}
    else:
        assert doc["artifacts"] is None
