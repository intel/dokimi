# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`tasks run`, `agent run` and `explore run` write a run directory (#94 R2, R-14; docs/run-directories.md)."""

from __future__ import annotations

import io
import json
import os
import tarfile
import sys
from pathlib import Path

import pytest

from dokimi import cli
from dokimi.artifacts import load_artifact
from dokimi.harnesses.models import HarnessResult
from dokimi.runner.plan import completeness
from dokimi.runs.resolve import resolve
from tests.cli_refusal import refusal

SWE_BENCH_ROWS = Path(__file__).parent / "fixtures" / "swebench" / "lite-2.json"
SWE_BENCH_ID = "pytest-dev__pytest-5227"
EXPLORE_TASK = """id: {id}
product: toy
query: Where is the answer?
references:
  - path: src/answer.py
    lines: [1, 2]
"""


@pytest.fixture
def cwd(tmp_path, monkeypatch) -> Path:
    """cwd is ``tmp_path``, the runs root its ``results/``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    monkeypatch.delenv("DOKIMI_RUN_ID", raising=False)
    return tmp_path


def _run(monkeypatch, *argv: str) -> None:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    cli.main()


def _ended(run_dir: Path) -> tuple[dict, dict, dict]:
    return (load_artifact("run", run_dir / "run.json"), load_artifact("plan", run_dir / "plan.v1.json"),
            load_artifact("result", run_dir / "result.v1.json"))


def _listed(run: dict) -> list[str]:
    """What run.json lists besides its plan and result."""
    return sorted(a["path"] for a in run["artifacts"] if a["kind"] not in ("plan", "result"))


def _cells(plan: dict, result: dict) -> list[tuple[str, str, int, str]]:
    by_id = {c["cell_id"]: c["status"] for c in result["cells"]}
    return [(c["arm"], c["task"], c["rep"], by_id[c["cell_id"]]) for c in plan["cells"]]


# --- tasks run ---------------------------------------------------------------------------------------------


def _task(root: Path, name: str) -> Path:
    task = root / name
    (task / "environment").mkdir(parents=True)
    (task / "tests").mkdir()
    (task / "instruction.md").write_text("Do it.", encoding="utf-8")
    (task / "task.toml").write_text('[metadata]\ntags = ["toy"]\n', encoding="utf-8")
    (task / "tests" / "test.sh").write_text("exit 0\n", encoding="utf-8")
    return task


class _Harness:
    """Passes ``toy-a`` and fails ``toy-b``; writes a file in its cell's directory, as a harness does."""

    def __init__(self, stop_on: str | None = None) -> None:
        self.stop_on = stop_on

    def run(self, task, *, model, output_dir, dry_run):
        if task.name == self.stop_on:
            raise KeyboardInterrupt
        Path(output_dir).mkdir(parents=True, exist_ok=True)
        (Path(output_dir) / "agent.log").write_text("ran\n", encoding="utf-8")
        passed = task.name == "toy-a"
        return HarnessResult("codex", task.name, [], 0, 0, 1.0 if passed else 0.0, passed)


@pytest.fixture
def tasks_root(cwd, monkeypatch) -> Path:
    from dokimi.harnesses import runner as runner_mod

    root = cwd / "tasks"
    for name in ("toy-a", "toy-b"):
        _task(root, name)
    harness = _Harness()
    monkeypatch.setattr(runner_mod, "create_harness", lambda hid, **kw: harness)
    return root


def _tasks_run(monkeypatch, *flags: str) -> None:
    _run(monkeypatch, "tasks", "run", "--tasks", "toy-a,toy-b", "--tasks-root", "tasks", "--harness", "codex",
         "--model", "m", *flags)


def test_tasks_run_out_dir_holds_the_run_its_cells_and_task_runs(tasks_root, cwd, monkeypatch):
    """docs/run-directories.md, `tasks run`: the cells' directories and task_runs.json in the run directory."""
    _tasks_run(monkeypatch, "--out-dir", "out")
    run, plan, result = _ended(cwd / "out")
    assert run["status"] == "complete" and run["stop"] is None
    assert _listed(run) == ["task_runs.json"]
    assert _cells(plan, result) == [("codex", "toy-a", 1, "pass"), ("codex", "toy-b", 1, "fail")]
    assert completeness(plan, result).complete
    assert (cwd / "out" / "toy-a" / "codex" / "run1" / "agent.log").is_file()  # the cell's own files, not copied
    task_runs = load_artifact("task_runs", cwd / "out" / "task_runs.json")
    assert task_runs["run_id"] == run["run_id"] and (cwd / "out" / "task_runs.md").is_file()
    assert not (cwd / "results").exists()


def test_tasks_run_json_names_the_run_directorys_files(tasks_root, cwd, monkeypatch, capsys):
    _tasks_run(monkeypatch, "--out-dir", "out", "--json")
    doc = json.loads(capsys.readouterr().out)
    assert doc["status"] == "complete" and [r["task"] for r in doc["data"]["results"]] == ["toy-a", "toy-b"]
    assert doc["artifacts"] == {"task_runs": str(Path("out") / "task_runs.json"),
                                "report": str(Path("out") / "task_runs.md")}


def test_tasks_run_without_out_dir_writes_where_it_always_did(tasks_root, cwd, monkeypatch):
    _tasks_run(monkeypatch)
    out = cwd / "results" / "task-runs"
    assert (out / "task_runs.json").is_file() and (out / "toy-a" / "codex" / "run1" / "agent.log").is_file()
    assert not (out / "run.json").exists()


@pytest.mark.parametrize("earlier, argv, message", [
    ("results/task-runs", (), "the output directory results/task-runs is in a run directory"),
    ("prev", ("--out", "prev/x.json"), "--out prev/x.json is in a run directory"),
])
def test_tasks_run_without_out_dir_leaves_a_run_directory_there_as_it_was(tasks_root, cwd, monkeypatch, earlier,
                                                                          argv, message):
    """A run made with `--out-dir` is not overwritten by a later run without --out-dir."""
    _tasks_run(monkeypatch, "--out-dir", earlier)
    before = {p: p.read_bytes() for p in (cwd / earlier).rglob("*") if p.is_file()}
    with refusal() as refused:
        _run(monkeypatch, "tasks", "run", "--tasks", "toy-a", "--tasks-root", "tasks", "--harness", "codex",
             "--model", "other", *argv)
    assert refused.code == 2 and message in refused.err
    assert {p: p.read_bytes() for p in (cwd / earlier).rglob("*") if p.is_file()} == before


def test_tasks_run_resume_takes_its_existing_out_dir_with_no_run_directory(tasks_root, cwd, monkeypatch):
    """docs/run-directories.md: `tasks run --resume` writes as before, its journal in the existing --out-dir: the
    directory is not refused as taken (the journal's own check refuses a task with no pinned image next)."""
    (cwd / "out").mkdir()
    (cwd / "out" / "notes.txt").write_text("an earlier attempt", encoding="utf-8")
    with refusal() as out:
        _tasks_run(monkeypatch, "--out-dir", "out", "--resume")
    assert out.code == 2 and "--resume needs a pinned local sha256 Docker image ID" in out.err
    assert not (cwd / "out" / "run.json").exists()


@pytest.mark.parametrize("journal", ["out", "out/toy-a"])
def test_tasks_run_resume_refuses_an_out_dir_in_a_run_directory(tasks_root, cwd, monkeypatch, journal):
    """docs/run-directories.md: "A run never writes into another run's directory", --resume's journal included."""
    _tasks_run(monkeypatch, "--out-dir", "out")
    before = sorted(p.relative_to(cwd).as_posix() for p in (cwd / "out").rglob("*"))
    with refusal() as out:
        _tasks_run(monkeypatch, "--out-dir", journal, "--resume")
    assert out.code == 2 and f"--out-dir {journal} is in a run directory" in out.err
    assert sorted(p.relative_to(cwd).as_posix() for p in (cwd / "out").rglob("*")) == before


@pytest.mark.parametrize("flag", ["--out", "--out-md"])
def test_tasks_run_resume_refuses_a_copy_in_a_run_directory(tasks_root, cwd, monkeypatch, flag):
    """--resume's journal is outside every run directory, and so are its --out and --out-md files."""
    _tasks_run(monkeypatch, "--out-dir", "prev")
    before = {p: p.read_bytes() for p in (cwd / "prev").rglob("*") if p.is_file()}
    (cwd / "journal").mkdir()
    with refusal() as out:
        _tasks_run(monkeypatch, "--out-dir", "journal", "--resume", flag, "prev/x")
    assert out.code == 2 and f"{flag} prev/x is in a run directory" in out.err
    assert {p: p.read_bytes() for p in (cwd / "prev").rglob("*") if p.is_file()} == before


def test_tasks_run_a_ctrl_c_leaves_the_run_incomplete_with_the_cell_before_it(tasks_root, cwd, monkeypatch):
    """docs/run-directories.md: Ctrl-C leaves `incomplete`, `interrupted`, the cells left `not_run`."""
    from dokimi.harnesses import runner as runner_mod

    harness = _Harness(stop_on="toy-b")
    monkeypatch.setattr(runner_mod, "create_harness", lambda hid, **kw: harness)
    with pytest.raises(KeyboardInterrupt):
        _tasks_run(monkeypatch, "--out-dir", "out")
    run, plan, result = _ended(cwd / "out")
    assert (run["status"], run["stop"]["reason"]) == ("incomplete", "interrupted")
    assert _cells(plan, result) == [("codex", "toy-a", 1, "pass"), ("codex", "toy-b", 1, "not_run")]
    assert not completeness(plan, result).complete


def test_tasks_run_out_gets_a_copy_once_the_run_ended(tasks_root, cwd, monkeypatch):
    _tasks_run(monkeypatch, "--out-dir", "out", "--out", "copy/runs.json")
    assert (cwd / "copy" / "runs.json").read_bytes() == (cwd / "out" / "task_runs.json").read_bytes()
    assert (cwd / "copy" / "runs.md").read_bytes() == (cwd / "out" / "task_runs.md").read_bytes()


def test_tasks_run_dry_run_plans_every_cell_not_run(tasks_root, cwd, monkeypatch):
    _tasks_run(monkeypatch, "--out-dir", "out", "--dry-run", "--reps", "2")
    run, plan, result = _ended(cwd / "out")
    assert run["status"] == "incomplete" and run["stop"] is None
    assert [(c["task"], c["rep"]) for c in plan["cells"]] == [("toy-a", 1), ("toy-a", 2), ("toy-b", 1), ("toy-b", 2)]
    assert {c["status"] for c in result["cells"]} == {"not_run"}
    assert {c["detail"] for c in result["cells"]} == {"--dry-run: no agent ran"}


@pytest.mark.parametrize("argv, message", [
    (("--out-dir", "taken"), "run directory taken already exists"),
    (("--out-dir", "out", "--out", "out/x.json"), "--out out/x.json is in a run directory"),
])
def test_tasks_run_refuses_a_taken_dir_or_a_copy_inside_it_before_any_cell(tasks_root, cwd, monkeypatch, argv,
                                                                           message):
    (cwd / "taken").mkdir()
    (cwd / "taken" / "notes.txt").write_text("mine", encoding="utf-8")
    with refusal() as out:
        _tasks_run(monkeypatch, *argv)
    assert out.code == 2 and message in out.err
    assert [p.name for p in (cwd / "taken").iterdir()] == ["notes.txt"] and not (cwd / "out").exists()


def test_tasks_run_refuses_a_task_named_as_a_file_of_the_run(cwd, monkeypatch):
    _task(cwd / "tasks", "task_runs.json")
    with refusal() as out:
        _run(monkeypatch, "tasks", "run", "--tasks", "task_runs.json", "--tasks-root", "tasks", "--harness", "codex",
             "--out-dir", "out")
    assert out.code == 2 and "task task_runs.json: its directory in run directory out" in out.err
    assert not (cwd / "out").exists()


def test_tasks_run_refuses_a_task_named_as_a_file_of_the_run_in_another_case(cwd, monkeypatch):
    """On a case-insensitive file system (Windows, macOS) the directory `Run.json` is the file `run.json`."""
    _task(cwd / "tasks", "Run.json")
    with refusal() as out:
        _run(monkeypatch, "tasks", "run", "--tasks", "Run.json", "--tasks-root", "tasks", "--harness", "codex",
             "--out-dir", "out")
    assert out.code == 2 and "task Run.json: its directory in run directory out" in out.err
    assert not (cwd / "out").exists()


def test_tasks_plan_pins_the_skill_a_harness_names(cwd):
    """`docker-claude-skill:./skill` runs with the skill's files: an edit to them is another subject."""
    from dokimi.runs.harness_plan import tasks_plan

    (cwd / "skill").mkdir()
    (cwd / "skill" / "SKILL.md").write_text("One way.", encoding="utf-8")

    def fingerprint(harness: str) -> str:
        plan = tasks_plan({"toy-a": cwd / "toy-a"}, [harness], model=None, repeats=1, command_template=None,
                          network=(), reason="--tasks")
        return plan["subjects"][0]["fingerprint"]

    (cwd / "skill" / "scripts").mkdir()
    (cwd / "skill" / "scripts" / "h.py").write_text("print(1)\n", encoding="utf-8")
    forms = ("docker-claude-skill:./skill", "docker-claude-skill:./skill/SKILL.md",
             "benchflow-skill:claude-agent-acp:./skill/SKILL.md")
    before = [fingerprint(h) for h in forms]
    assert [fingerprint(h) for h in forms] == before
    (cwd / "skill" / "SKILL.md").write_text("Another way.", encoding="utf-8")
    edited = [fingerprint(h) for h in forms]
    assert all(a != b for a, b in zip(edited, before, strict=True))
    (cwd / "skill" / "scripts" / "h.py").write_text("print(2)\n", encoding="utf-8")  # the SKILL.md form too
    assert all(a != b for a, b in zip((fingerprint(h) for h in forms), edited, strict=True))
    codex = fingerprint("codex")
    (cwd / "codex").mkdir()  # a harness id that names no skill is its text alone, whatever cwd holds
    (cwd / "codex" / "notes.txt").write_text("stray", encoding="utf-8")
    assert fingerprint("codex") == codex


@pytest.mark.skipif(sys.platform == "win32", reason="directory symlinks need privileges on Windows")
def test_harness_plans_pin_a_directory_link_by_what_it_points_to(cwd):
    """A link `scripts -> impl-a` retargeted to `impl-b`, or an edit below an outside target, is another
    harness, helper and task: the harness copies the tree the link points to."""
    from dokimi.runs.harness_plan import agent_plan, tasks_plan

    for name in ("impl-a", "impl-b"):
        (cwd / "skill" / name).mkdir(parents=True)
        (cwd / "skill" / name / "run.py").write_text(f"print('{name}')\n", encoding="utf-8")
    (cwd / "skill" / "SKILL.md").write_text("One way.", encoding="utf-8")
    (cwd / "outside").mkdir()
    (cwd / "outside" / "data.txt").write_text("1", encoding="utf-8")
    (cwd / "skill" / "data").symlink_to(cwd / "outside", target_is_directory=True)
    (cwd / "skill" / "scripts").symlink_to("impl-a", target_is_directory=True)

    def fingerprints() -> tuple[str, str, str]:
        tasks = tasks_plan({"skill": cwd / "skill"}, ["docker-claude-skill:skill"], model=None, repeats=1,
                           command_template=None, network=(), reason="--tasks")
        agent = agent_plan({"t": cwd / "t"}, [("codex", "m")], {"h": cwd / "skill"}, repeats=1, route=())
        return tasks["subjects"][0]["fingerprint"], tasks["suites"][0]["hash"], agent["subjects"][1]["fingerprint"]

    before = fingerprints()
    assert fingerprints() == before
    (cwd / "skill" / "scripts").unlink()
    (cwd / "skill" / "scripts").symlink_to("impl-b", target_is_directory=True)
    retargeted = fingerprints()
    assert all(a != b for a, b in zip(retargeted, before, strict=True))
    (cwd / "outside" / "data.txt").write_text("2", encoding="utf-8")
    assert all(a != b for a, b in zip(fingerprints(), retargeted, strict=True))


@pytest.mark.parametrize(("harness", "refs"), [
    ("docker-probe:skill", ["skill"]), ("docker-claude-skill:skill/SKILL.md", ["skill"]), ("benchflow-skill:claude-agent-acp:skills", ["skills"]),
    ("benchflow-skill:claude-agent-acp:skill/SKILL.md", ["skill"]),
    ("benchflow-selfgen:claude-agent-acp:creator", ["creator"]), ("benchflow-skill:claude-agent-acp", []),
    ("docker-claude-skill:missing", []), ("docker-claude-skill:skill/other.md", []), ("codex", []),
])
def test_harness_content_refs_name_the_directories_a_harness_runs_with(cwd, harness, refs):
    from dokimi.harnesses.registry import content_refs

    (cwd / "skill").mkdir()
    (cwd / "skill" / "SKILL.md").write_text("One way.", encoding="utf-8")
    (cwd / "skill" / "other.md").write_text("Not a skill.", encoding="utf-8")  # the harness refuses it
    assert [Path(ref).absolute().relative_to(cwd).as_posix() for ref in content_refs(harness)] == refs


@pytest.mark.parametrize("harness", ["benchflow-skill:claude-agent-acp:~/skills",
                                     "benchflow-skill:claude-agent-acp:~/skills/SKILL.md",
                                     "benchflow-selfgen:claude-agent-acp:~/skills"])
def test_harness_content_refs_expand_a_home_directory_as_benchflow_does(cwd, monkeypatch, harness):
    from dokimi.harnesses.registry import content_refs

    monkeypatch.setenv("HOME", str(cwd / "home"))
    (cwd / "home" / "skills").mkdir(parents=True)
    (cwd / "home" / "skills" / "SKILL.md").write_text("One way.", encoding="utf-8")
    assert content_refs(harness) == [str(cwd / "home" / "skills")]


def test_tasks_run_the_plan_pins_the_tasks_content(tasks_root, cwd, monkeypatch):
    from dokimi.runner.plan import plan_digest

    _tasks_run(monkeypatch, "--out-dir", "one")
    (tasks_root / "toy-a" / "instruction.md").write_text("Do it differently.", encoding="utf-8")
    _tasks_run(monkeypatch, "--out-dir", "two")
    _tasks_run(monkeypatch, "--out-dir", "three", "--command-template", "run {task}")
    digests = [plan_digest(load_artifact("plan", cwd / d / "plan.v1.json")) for d in ("one", "two", "three")]
    assert len(set(digests)) == 3


def test_tasks_run_swe_bench_all_reads_the_rows_once_and_warns_once(cwd, monkeypatch, capsys):
    from dokimi.harnesses import runner as runner_mod
    from dokimi.harnesses import swebench

    class Harness:
        def run(self, task, *, model, output_dir, dry_run):
            return HarnessResult("docker-oracle", task.name, [], 0, 0, 1.0, True)

    monkeypatch.setattr(runner_mod, "create_harness", lambda hid, **kw: Harness())
    monkeypatch.setitem(swebench.KNOWN_BAD, SWE_BENCH_ID, "known bad in this test")
    reads = []
    real = swebench.read_instances
    monkeypatch.setattr(swebench, "read_instances", lambda path: reads.append(path) or real(path))
    _run(monkeypatch, "tasks", "run", "--swe-bench", str(SWE_BENCH_ROWS), "--all", "--harness", "docker-oracle",
         "--out-dir", "out")
    assert capsys.readouterr().err.count("known-bad rows") == 1
    assert len(reads) == 2  # the known-bad count and the rows, once each, as without --out-dir
    _, plan, _ = _ended(cwd / "out")
    assert [c["task"] for c in plan["cells"]] == ["django__django-11099"]


def test_tasks_run_swe_bench_rows_are_staged_in_the_run_directory(cwd, monkeypatch):
    from dokimi.harnesses import runner as runner_mod
    seen = []

    class Harness:
        def run(self, task, *, model, output_dir, dry_run):
            seen.append(task.path)
            return HarnessResult("docker-oracle", task.name, [], 0, 0, 1.0, True)

    monkeypatch.setattr(runner_mod, "create_harness", lambda hid, **kw: Harness())
    _run(monkeypatch, "tasks", "run", "--swe-bench", str(SWE_BENCH_ROWS), "--tasks", SWE_BENCH_ID, "--harness", "docker-oracle",
         "--out-dir", "out")
    run, plan, result = _ended(cwd / "out")
    assert run["status"] == "complete" and [c["status"] for c in result["cells"]] == ["pass"]
    assert seen == [cwd / "out" / "swe-bench-tasks" / SWE_BENCH_ID] and seen[0].is_dir()


# --- agent run ---------------------------------------------------------------------------------------------


def _agent_task(path: Path) -> Path:
    path.mkdir()
    (path / "instruction.md").write_text("Run a fit", encoding="utf-8")
    (path / "task.toml").write_text(
        '[metadata]\nusage_group = "Core"\n[verifier]\nhost_command = ["{python}", "{task_path}/checker.py"]\n',
        encoding="utf-8")
    return path


@pytest.fixture
def agent_task(cwd, monkeypatch) -> Path:
    """A task whose controls pass; codex with no credential makes every session inconclusive, with no process."""
    from dokimi.agent_run import adapters, runner

    monkeypatch.setattr(adapters, "_WINDOWS", False)
    monkeypatch.setattr(runner, "check_controls", lambda tasks, mode, **kw: {"mode": mode, "tasks": [
        {"task": t.name, "status": "PASS", "task_digest": runner.task_control_digest(t.path)} for t in tasks]})
    monkeypatch.delenv("DOKIMI_AGENT_TEST_CREDENTIAL", raising=False)
    return _agent_task(cwd / "task")


def _agent_run(monkeypatch, *flags: str) -> None:
    _run(monkeypatch, "agent", "run", "--tasks", "task", "--agent", "codex=m", "--key-env",
         "DOKIMI_AGENT_TEST_CREDENTIAL", "--reps", "2", *flags)


def test_agent_run_out_dir_holds_the_run_its_sessions_and_agent_run_json(agent_task, cwd, monkeypatch):
    with pytest.raises(SystemExit) as exc:
        _agent_run(monkeypatch, "--out-dir", "out")
    assert exc.value.code == 3
    run, plan, result = _ended(cwd / "out")
    assert run["status"] == "complete" and _listed(run) == ["agent-run.json"]
    assert _cells(plan, result) == [("codex/base", "task", 1, "inconclusive"), ("codex/base", "task", 2, "inconclusive")]
    assert all("DOKIMI_AGENT_TEST_CREDENTIAL" in c["detail"] for c in result["cells"])
    agent_run = load_artifact("agent_run", cwd / "out" / "agent-run.json")
    assert agent_run["run_id"] == run["run_id"] and (cwd / "out" / "session-00002" / "session.json").is_file()


def test_agent_run_a_ctrl_c_leaves_the_run_incomplete_with_the_session_before_it(agent_task, cwd, monkeypatch):
    from dokimi.agent_run.runner import Run

    real = Run.session
    calls = []

    def session(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Run, "session", session)
    with pytest.raises(KeyboardInterrupt):
        _agent_run(monkeypatch, "--out-dir", "out")
    run, plan, result = _ended(cwd / "out")
    assert (run["status"], run["stop"]["reason"]) == ("incomplete", "interrupted")
    assert [c["status"] for c in result["cells"]] == ["inconclusive", "not_run"]
    assert _listed(run) == []  # agent-run.json is written only once every session ran


def test_agent_run_a_session_cap_leaves_the_run_incomplete_with_its_reason(agent_task, cwd, monkeypatch):
    with pytest.raises(SystemExit) as exc:
        _agent_run(monkeypatch, "--out-dir", "out", "--max-calls", "1")
    assert exc.value.code == 3
    run, plan, result = _ended(cwd / "out")
    assert (run["status"], run["stop"]["reason"]) == ("incomplete", "call_cap")
    assert "session cap reached: 1 of 1" in run["stop"]["detail"]
    assert [c["status"] for c in result["cells"]] == ["inconclusive", "not_run"]
    assert len(json.loads((cwd / "out" / "agent-run.json").read_text(encoding="utf-8"))["sessions"]) == 1


def test_agent_run_dry_run_takes_the_out_dir_a_run_takes_and_refuses_what_it_refuses(agent_task, cwd, monkeypatch):
    (cwd / "empty").mkdir()
    with refusal() as out:
        _agent_run(monkeypatch, "--out-dir", "empty", "--dry-run")
    assert out.code == 0 and "Planned sessions: 2" in out.out and list((cwd / "empty").iterdir()) == []
    (cwd / "taken").mkdir()
    (cwd / "taken" / "notes.txt").write_text("mine", encoding="utf-8")
    with refusal() as out:
        _agent_run(monkeypatch, "--out-dir", "taken", "--dry-run")
    assert out.code == 2 and "run directory taken already exists" in out.err


def test_agent_run_refuses_a_taken_out_dir_before_any_session(agent_task, cwd, monkeypatch):
    (cwd / "out").mkdir()
    (cwd / "out" / "notes.txt").write_text("mine", encoding="utf-8")
    with refusal() as out:
        _agent_run(monkeypatch, "--out-dir", "out")
    assert out.code == 2 and "run directory out already exists" in out.err
    assert [p.name for p in (cwd / "out").iterdir()] == ["notes.txt"]


def test_agent_run_an_out_dir_in_the_task_is_refused_before_the_directory_is_made(agent_task, cwd, monkeypatch):
    with refusal() as out:
        _agent_run(monkeypatch, "--out-dir", "task/out")
    assert out.code == 2 and "--out-dir must be outside the task directories" in out.err
    assert not (cwd / "task" / "out").exists()


# --- explore run -------------------------------------------------------------------------------------------


@pytest.fixture
def explore_root(cwd) -> Path:
    root = cwd / "explore"
    root.mkdir()
    for task in ("find-a", "find-b"):
        (root / f"{task}.yaml").write_text(EXPLORE_TASK.format(id=task), encoding="utf-8")
    (cwd / "src").mkdir()
    (cwd / "src" / "answer.py").write_text("a = 1\nb = 2\n", encoding="utf-8")
    return root


def _explore_run(monkeypatch, *flags: str) -> None:
    _run(monkeypatch, "explore", "run", "--all", "--tasks-root", "explore", "--repo-root", ".", *flags)


def test_explore_run_out_dir_holds_the_run_and_explore_runs_json(explore_root, cwd, monkeypatch):
    _explore_run(monkeypatch, "--out-dir", "out", "--out-md", "report.md")
    run, plan, result = _ended(cwd / "out")
    assert run["status"] == "complete" and _listed(run) == ["explore_runs.json"]
    assert _cells(plan, result) == [("oracle", "find-a", 1, "inconclusive"), ("empty", "find-a", 1, "inconclusive"),
                                    ("oracle", "find-b", 1, "inconclusive"), ("empty", "find-b", 1, "inconclusive")]
    details = {c["detail"].split(";")[0] for c in result["cells"]}
    assert details == {"file_f1 1.000", "file_f1 0.000"}
    assert load_artifact("explore_runs", cwd / "out" / "explore_runs.json")["run_id"] == run["run_id"]
    assert (cwd / "report.md").is_file()


def test_explore_run_without_out_dir_leaves_a_run_directory_there_as_it_was(explore_root, cwd, monkeypatch):
    _explore_run(monkeypatch, "--out-dir", "results/explore-runs")
    out = cwd / "results" / "explore-runs"
    before = {p: p.read_bytes() for p in out.rglob("*") if p.is_file()}
    with refusal() as refused:
        _explore_run(monkeypatch, "--arm", "oracle")
    assert refused.code == 2 and "the output directory results/explore-runs is in a run directory" in refused.err
    assert {p: p.read_bytes() for p in out.rglob("*") if p.is_file()} == before


def test_explore_run_without_out_dir_writes_where_it_always_did(explore_root, cwd, monkeypatch):
    _explore_run(monkeypatch)
    assert (cwd / "results" / "explore-runs" / "explore_runs.json").is_file()
    assert not (cwd / "results" / "explore-runs" / "run.json").exists()


@pytest.mark.parametrize("argv, message", [
    (("--out-dir", "out", "--out", "out/x.json"), "--out out/x.json is in a run directory"),
    (("--out-dir", "out", "--out-md", "out/x.md"), "--out-md out/x.md is in a run directory"),
])
def test_explore_run_refuses_a_copy_in_its_run_directory_before_any_arm(explore_root, cwd, monkeypatch, argv,
                                                                       message):
    with refusal() as out:
        _explore_run(monkeypatch, *argv)
    assert out.code == 2 and message in out.err
    assert not (cwd / "out").exists()


def test_explore_run_refuses_a_task_named_as_a_file_of_the_run(explore_root, cwd, monkeypatch):
    (explore_root / "bad.yaml").write_text(EXPLORE_TASK.format(id="explore_runs.json"), encoding="utf-8")
    with refusal() as out:
        _explore_run(monkeypatch, "--out-dir", "out")
    assert out.code == 2 and "task explore_runs.json: its directory in run directory out" in out.err
    assert not (cwd / "out").exists()


def test_explore_run_refuses_a_task_whose_path_starts_with_a_file_of_the_run(explore_root, cwd, monkeypatch):
    """A command arm writes `out/<id>/<arm>`: the id `run.json/child` would put a directory where run.json is."""
    (explore_root / "bad.yaml").write_text(EXPLORE_TASK.format(id="run.json/child"), encoding="utf-8")
    with refusal() as out:
        _explore_run(monkeypatch, "--arm", "command:true", "--out-dir", "out")
    assert out.code == 2 and "task run.json/child: its directory in run directory out" in out.err
    assert not (cwd / "out").exists()


@pytest.mark.parametrize("task_id", ["child/../run.json", "..", "child/..", "/abs/child"])
def test_explore_run_refuses_a_task_whose_directory_is_not_below_the_run(explore_root, cwd, monkeypatch, task_id):
    """`out/child/../run.json/<arm>` is `out/run.json/<arm>`; `..` or an absolute id writes outside `out`."""
    (explore_root / "bad.yaml").write_text(EXPLORE_TASK.format(id=task_id), encoding="utf-8")
    with refusal() as out:
        _explore_run(monkeypatch, "--arm", "command:true", "--out-dir", "out")
    assert out.code == 2 and f"task {task_id}:" in out.err
    assert not (cwd / "out").exists()


def test_explore_run_refuses_a_task_named_twice_before_any_arm(explore_root, cwd, monkeypatch):
    """A plan's cell ids are unique: `--tasks find-a,find-a` would plan one cell twice."""
    with refusal() as out:
        _run(monkeypatch, "explore", "run", "--tasks", "find-a,find-a", "--tasks-root", "explore", "--repo-root", ".",
             "--out-dir", "out")
    assert out.code == 2 and "Repeated task: find-a" in out.err
    assert not (cwd / "out").exists()


def test_explore_run_the_plan_reads_an_arm_spec_as_text_not_as_a_file(explore_root, cwd, monkeypatch):
    """A file named as an arm in the working directory is not the arm: the arm's subject stays the same (the
    repository is the working directory here, so the suite changes with the file)."""
    _explore_run(monkeypatch, "--out-dir", "one")
    (cwd / "oracle").write_text("unrelated\n", encoding="utf-8")
    _explore_run(monkeypatch, "--out-dir", "two")
    one, two = (load_artifact("plan", cwd / d / "plan.v1.json")["subjects"] for d in ("one", "two"))
    assert one == two and [s["id"] for s in one] == ["oracle", "empty"]


def test_explore_run_the_plan_pins_the_repository_the_task_is_scored_against(explore_root, cwd, monkeypatch):
    """The explorer reads `--repo-root`: an edit to a source file there is another plan, the YAML unchanged."""
    from dokimi.runner.plan import plan_digest

    def run(out: str) -> str:
        _run(monkeypatch, "explore", "run", "--all", "--tasks-root", "explore", "--repo-root", "src",
             "--out-dir", out)
        return plan_digest(load_artifact("plan", cwd / out / "plan.v1.json"))

    one = run("one")
    assert run("two") == one
    (cwd / "src" / "answer.py").write_text("a = 1\nb = 3\n", encoding="utf-8")
    assert run("three") != one


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads a directory without its modes")
def test_explore_run_refuses_a_repository_it_cannot_read_before_any_arm(explore_root, cwd, monkeypatch):
    """A subtree the plan cannot read would leave the rest of the repository unpinned: exit 2, no run directory."""
    (cwd / "src" / "locked").mkdir()
    (cwd / "src" / "locked").chmod(0)
    try:
        with refusal() as refused:
            _run(monkeypatch, "explore", "run", "--all", "--tasks-root", "explore", "--repo-root", "src",
                 "--out-dir", "out")
    finally:
        (cwd / "src" / "locked").chmod(0o755)
    assert refused.code == 2 and f"cannot read the repository {cwd / 'src'}" in refused.err
    assert not (cwd / "out").exists()


def test_explore_run_a_missing_repository_runs_as_without_out_dir(explore_root, cwd, monkeypatch):
    """No tree hides no edit: the plan pins it as absent, and the arms run as they do without --out-dir."""
    _run(monkeypatch, "explore", "run", "--all", "--tasks-root", "explore", "--repo-root", "nowhere", "--out-dir", "out")
    run, _, result = _ended(cwd / "out")
    assert run["status"] == "complete" and len(result["cells"]) == 4


def test_explore_plan_leaves_its_run_directory_out_of_the_repository(cwd):
    from dokimi.runs.harness_plan import explore_plan

    (cwd / "repo" / "out").mkdir(parents=True)
    (cwd / "repo" / "a.py").write_text("a = 1\n", encoding="utf-8")
    task = [("find-a", cwd / "find-a.yaml", cwd / "repo")]
    before = explore_plan(task, ["oracle"], model=None, home=cwd / "repo" / "out")["suites"]
    (cwd / "repo" / "out" / "explore_runs.json").write_text("{}", encoding="utf-8")
    assert explore_plan(task, ["oracle"], model=None, home=cwd / "repo" / "out")["suites"] == before
    assert explore_plan(task, ["oracle"], model=None, home=cwd / "elsewhere")["suites"] != before


def test_explore_run_a_failed_explorer_is_an_infra_error(explore_root, cwd, monkeypatch):
    _explore_run(monkeypatch, "--out-dir", "out", "--arm", "command:false")
    _, plan, result = _ended(cwd / "out")
    assert [c["status"] for c in result["cells"]] == ["infra_error", "infra_error"]
    assert result["cells"][0]["detail"] == "the explorer exited 1"


def test_explore_run_a_ctrl_c_leaves_the_run_incomplete_with_the_cells_before_it(explore_root, cwd, monkeypatch):
    from dokimi.explore import StaticExplorer

    real = StaticExplorer.explore
    calls = []

    def explore(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 3:
            raise KeyboardInterrupt
        return real(self, *args, **kwargs)

    monkeypatch.setattr(StaticExplorer, "explore", explore)
    with pytest.raises(KeyboardInterrupt):
        _explore_run(monkeypatch, "--out-dir", "out", "--out", "copy.json")
    run, _, result = _ended(cwd / "out")
    assert (run["status"], run["stop"]["reason"]) == ("incomplete", "interrupted")
    assert [c["status"] for c in result["cells"]] == ["inconclusive", "inconclusive", "not_run", "not_run"]
    assert not (cwd / "copy.json").exists()


# --- every leaf ---------------------------------------------------------------------------------------------


def _leaf_runs(kind: str, monkeypatch, cwd: Path, run_ids: tuple[str, ...]) -> str:
    """Run the ``kind`` leaf once per run id into ``results/<run id>``; the artifact's file name."""
    for run_id in run_ids:
        monkeypatch.setenv("DOKIMI_RUN_ID", run_id)
        flags = ("--out-dir", f"results/{run_id}")
        if kind == "task_runs":
            _tasks_run(monkeypatch, *flags)
        elif kind == "agent_run":
            with pytest.raises(SystemExit):
                _agent_run(monkeypatch, *flags)
        else:
            _explore_run(monkeypatch, *flags)
    monkeypatch.delenv("DOKIMI_RUN_ID")
    return {"task_runs": "task_runs.json", "agent_run": "agent-run.json", "explore_runs": "explore_runs.json"}[kind]


@pytest.fixture(params=["task_runs", "agent_run", "explore_runs"])
def leaf(request, cwd) -> str:
    request.getfixturevalue({"task_runs": "tasks_root", "agent_run": "agent_task",
                             "explore_runs": "explore_root"}[request.param])
    return request.param


def test_runs_list_show_export_and_rm_treat_the_directory_as_one_run(leaf, cwd, monkeypatch, capsysbinary):
    """docs/run-directories.md: artifacts "carry the run's envelope like any artifact, so runs list groups them,
    with run.json, as one run"; docs/runs.md: `runs export RUN` bundles one run directory."""
    name = _leaf_runs(leaf, monkeypatch, cwd, ("run-a", "run-b"))
    capsysbinary.readouterr()

    def out(*argv: str) -> bytes:
        _run(monkeypatch, "runs", *argv)
        return capsysbinary.readouterr().out

    assert sorted(r["run_id"] for r in json.loads(out("list", "--json"))["data"]["runs"]) == ["run-a", "run-b"]
    assert sorted(a["path"] for a in json.loads(out("show", "run-a", "--json"))["data"]["artifacts"]) == sorted(
        [f"run-a/{name}", "run-a/plan.v1.json", "run-a/result.v1.json", "run-a/run.json"])
    with tarfile.open(fileobj=io.BytesIO(out("export", "run-a")), mode="r:gz") as bundle:
        assert {Path(n).name for n in bundle.getnames()} == {"bundle.json", "run.json", "plan.v1.json",
                                                             "result.v1.json", name}
    out("rm", "run-a")
    assert not (cwd / "results" / "run-a" / "run.json").exists()
    assert (cwd / "results" / "run-b" / "run.json").is_file()
    left = {p.relative_to(cwd / "results" / "run-a").parts[0] for p in (cwd / "results" / "run-a").rglob("*")}
    assert left == {"task_runs": {"toy-a", "toy-b"}, "agent_run": {"session-00001", "session-00002"},
                    "explore_runs": set()}[leaf]  # the cells' output is no artifact: it stays (run-directories.md)


def test_a_run_reference_resolves_to_its_artifact(leaf, cwd, monkeypatch):
    """docs/runs.md: a command that reads an artifact takes the run that wrote it, by its directory or run_id."""
    name = _leaf_runs(leaf, monkeypatch, cwd, ("run-a",))
    assert resolve("run-a", leaf, flag="--from") == str(Path("results") / "run-a" / name)
    assert resolve("results/run-a", leaf, flag="--from") == str(Path("results") / "run-a" / name)
