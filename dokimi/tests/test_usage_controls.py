# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import os
import stat
import sys
from functools import partial
from pathlib import Path

import pytest

from dokimi import process
from dokimi.agent_run.adapters import Route
from dokimi.agent_run.authoring import propose
from dokimi.agent_run.controls import check_controls, task_control_digest
from dokimi.agent_run.runner import Agent, Run
from dokimi.artifacts import save_artifact
from dokimi.commands.eval_coverage import _controlled
from dokimi.eval_coverage import read_eval_rows
from dokimi.harnesses.models import HarnessResult
from dokimi.harnesses.tasks import load_task
from tests.fast_venv import without_pip


@pytest.fixture
def task(tmp_path):
    root = tmp_path / "tasks" / "core"
    for kind, outcome in [("good", "42"), ("wrong", "41")]:
        control = root / "controls" / kind
        control.mkdir(parents=True)
        (control / "answer.txt").write_text(outcome, encoding="utf-8")
        (control / "transcript.jsonl").write_text('{"type":"fixture"}\n', encoding="utf-8")
    (root / "task.toml").write_text(
        '[metadata]\nsource = "synthetic"\nusage_group = "Core"\n'
        '[verifier]\nhost_command = ["{python}", "{checker}", "{transcript}"]\n', encoding="utf-8",
    )
    (root / "instruction.md").write_text("Compute 42.\n", encoding="utf-8")
    (root / "check.py").write_text(
        'import json, sys\nfrom pathlib import Path\n'
        'if Path("transcript.jsonl").exists() or json.loads(Path(sys.argv[1]).read_text())["type"] != "fixture":\n'
        '    raise ValueError("misplaced fixture")\n'
        'answer = Path("answer.txt").read_text()\n'
        'print(json.dumps(dict(correct=answer == "42", integrity=True, no_hallucination=True, '
        'process=dict(friction=12, speed=10, efficiency=10, recovery=8, docs=10))))\n', encoding="utf-8",
    )
    return load_task(root)


@pytest.fixture(autouse=True)
def _mapper_answers_n1(monkeypatch):
    """The model mapper: every eval grades node n1 (the coverage map is built by dokimi, not read from the tasks)."""
    from dokimi.novelty.client import LLMClient

    def transport(self, prompt, system, *, accept=None, draw=0):
        return json.dumps({"nodes": ["n1"]}), None

    original = LLMClient._default_transport
    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    return original


def in_process_runner(monkeypatch):
    """A runner with no child process: a venv is a directory and the checker script runs in this interpreter."""
    import contextlib
    import io
    import runpy
    import sys

    def runner(argv, *, cwd, **kwargs):
        if list(argv[1:3]) == ["-m", "venv"]:
            python = Path(argv[-1]) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            python.parent.mkdir(parents=True)
            python.touch()
            return process.Completed(tuple(argv), 0, b"")
        out = io.StringIO()
        with monkeypatch.context() as patch, contextlib.redirect_stdout(out):
            patch.chdir(cwd)
            patch.setattr(sys, "argv", [str(arg) for arg in argv[1:]])
            try:
                runpy.run_path(str(argv[1]), run_name="__main__")
            except (ValueError, OSError, SystemExit):
                return process.Completed(tuple(argv), 1, b"")
        return process.Completed(tuple(argv), 0, out.getvalue().encode())

    return runner


def test_free_control_check_gates_coverage_and_expires_after_checker_change(task, tmp_path, monkeypatch, capsys):
    runner = in_process_runner(monkeypatch)
    record = check_controls([task], "host", runner=runner)
    row = record["tasks"][0]
    assert (row["status"], row["good"], row["wrong"]) == ("PASS", "PASS", "FAIL")
    assert record["mostly_synthetic"] and record["source_mix"]["synthetic"] == 1
    report = tmp_path / "controls.json"
    save_artifact("eval_controls", record, report)
    labels = read_eval_rows(task.path.parent)
    assert _controlled(labels, task.path.parent, str(report))[0] == {(r.source, r.id) for r in labels}

    from dokimi import cli

    graph = tmp_path / "need-graph.json"
    graph.write_text(json.dumps({"artifact_name": "fixture", "nodes": [
        {"id": "n1", "text": "Fit", "path_class": "core"},
        {"id": "n2", "text": "Recover", "path_class": "rare_critical"},
    ]}), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "coverage", str(task.path.parent), "--graph", str(graph),
                                     "--controls-report", str(report), "--json"])
    with pytest.raises(SystemExit, match="1"):
        cli.main()
    assert json.loads(capsys.readouterr().out)["data"]["coverage"]["weighted"] == 0.5

    script = task.path / "check.py"
    script.write_text(script.read_text().replace('answer == "42"', 'answer in {"42", "41"}'), encoding="utf-8")
    approved, controls = _controlled(labels, task.path.parent, str(report))
    assert approved == set() and not controls["mostly_synthetic"] and controls["excluded"] == 1
    blocked = Run([task], [Agent("codex", "m")], Route("litellm", None, "LITELLM_KEY"),
                  "host", 1, tmp_path / "blocked", runner=runner).execute()
    assert blocked["controls"]["tasks"][0]["wrong"] == "PASS"
    assert blocked["sessions"][0]["reason"] == "checker controls FAIL (good PASS, wrong PASS)"


def test_proposal_skips_covered_and_out_of_scope_needs(task, tmp_path):
    nodes = [{"id": id_, "text": text, "path_class": kind} for id_, text, kind in [
        ("n1", "Compute", "core"), ("n2", "Diagnose", "rare_critical"), ("n3", "Display", "out_of_scope"),
    ]]
    drafts = propose({"artifact_name": "fixture", "nodes": nodes}, {"n1"}, tmp_path / "drafts", "Diagnose")
    assert [draft["need"] for draft in drafts] == ["n2"]
    draft = load_task(drafts[0]["path"])
    assert "needs" not in draft.metadata
    assert draft.metadata["usage_group"] == "Diagnose"
    assert "INCONCLUSIVE" in (draft.path / "check.py").read_text()


def test_owner_interview_rejects_incomplete_phrasings(tmp_path):
    key = {"product": "Fixture", "tasks": ["Fit data"], "questions": [
        {"id": str(i), "phrasings": ["What?", "How?", "When?"], "answer": "Use fit"} for i in range(10)
    ]}
    key["questions"][0]["phrasings"].pop()
    with pytest.raises(ValueError, match="phrasings"):
        save_artifact("answer_key", key, tmp_path / "rejected.json")
    key["questions"][0]["phrasings"].append("Where?")
    out = tmp_path / "answer-key.json"
    save_artifact("answer_key", key, out)
    assert json.loads(out.read_text())["questions"][0]["phrasings"][-1] == "Where?"


@pytest.mark.parametrize(("wrong", "expected"), [(0.0, "PASS"), (1.0, "FAIL"), (None, "INCONCLUSIVE")])
def test_docker_controls_hold_the_verifier_constant(task, monkeypatch, wrong, expected):
    from dokimi.agent_run import controls

    oracle = task.solution_dir / "solve.sh"
    oracle.parent.mkdir()
    oracle.write_text("correct solution", encoding="utf-8")
    (task.path / "controls/wrong/solve.sh").write_text("plausible wrong", encoding="utf-8")
    verifier = task.tests_dir / "test.sh"
    verifier.parent.mkdir()
    verifier.write_text("same verifier", encoding="utf-8")
    calls = []

    class Docker:
        def run(self, subject, *, output_dir):
            assert (subject.tests_dir / "test.sh").read_text(encoding="utf-8") == "same verifier"
            text = (subject.solution_dir / "solve.sh").read_text(encoding="utf-8")
            calls.append(text)
            reward = 1.0 if text == "correct solution" else wrong
            return HarnessResult("docker-oracle", subject.name, [], 0, 0, reward, reward == 1.0)

    monkeypatch.setattr(controls.shutil, "which", lambda name: name)
    monkeypatch.setattr(controls, "create_harness", lambda name, **kwargs: Docker())
    report = check_controls([task], "docker")
    assert calls == ["correct solution", "plausible wrong"]
    assert report["tasks"][0]["status"] == expected
    assert report["mostly_synthetic"] is (expected == "PASS")
    assert oracle.read_text(encoding="utf-8") == "correct solution"


def test_command_uses_control_artifact_and_blocks_without_model_calls(task, tmp_path, monkeypatch, capsys):
    from dokimi import cli
    from dokimi.agent_run import controls, runner

    monkeypatch.setattr(controls, "check_controls", partial(controls.check_controls, runner=without_pip))
    monkeypatch.setattr(runner, "Run", partial(Run, runner=without_pip))

    evidence = tmp_path / "verified"
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "check", str(task.path), "--controls", "--mode", "host",
                                     "--out-dir", str(evidence), "--json"])
    cli.main()
    assert json.loads(capsys.readouterr().out)["data"]["tasks"][0]["wrong"] == "FAIL"
    assert (evidence / "eval-controls.json").is_file()

    task = load_task(task.path)
    (task.path / "controls/wrong/answer.txt").unlink()
    monkeypatch.setattr("sys.argv", ["dokimi", "agent", "run", "--tasks", str(task.path), "--agent", "codex=m",
                                     "--out-dir", str(tmp_path / "run"), "--reps", "1", "--json"])
    with pytest.raises(SystemExit, match="3"):
        cli.main()
    result = json.loads(capsys.readouterr().out)
    assert result["cost"]["calls"] == 0
    assert result["data"]["controls"]["tasks"][0]["wrong"] == "INCONCLUSIVE"
    assert result["data"]["sessions"][0]["points"] is None


def test_authoring_commands_write_a_draft_and_owner_key(task, tmp_path, monkeypatch, capsys):
    from dokimi import cli

    graph = tmp_path / "graph.json"
    graph.write_text(json.dumps({"artifact_name": "fixture", "nodes": [
        {"id": "n1", "text": "Compute", "path_class": "core"},
        {"id": "n2", "text": "Diagnose", "path_class": "rare_critical"},
    ]}), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "coverage", str(task.path.parent), "--graph", str(graph)])
    cli.main()  # the map that propose reads is built first: its mapper is the stub above
    capsys.readouterr()
    drafts = tmp_path / "drafts"
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "tasks", "propose", "--graph", str(graph),
                                     "--evals", str(task.path.parent), "--out-dir", str(drafts), "--json"])
    cli.main()
    assert [row["need"] for row in json.loads(capsys.readouterr().out)["data"]["drafts"]] == ["n2"]
    key = {"product": "Fixture", "tasks": ["Diagnose"], "questions": [
        {"id": str(i), "phrasings": ["What?", "How?", "When?"], "answer": "Use fit"} for i in range(10)
    ]}
    answers, published = tmp_path / "answers.json", tmp_path / "published.json"
    save_artifact("answer_key", key, answers)
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "tasks", "interview", "--answers", str(answers),
                                     "--out", str(published), "--json"])
    cli.main()
    assert json.loads(capsys.readouterr().out)["data"]["questions"] == key["questions"]
    assert published.is_file()


def test_missing_source_and_container_are_distinct_gate_outcomes(task, monkeypatch):
    from dokimi.agent_run import controls

    oracle = task.solution_dir / "solve.sh"
    oracle.parent.mkdir()
    oracle.touch()
    (task.path / "controls/wrong/solve.sh").touch()
    monkeypatch.setattr(controls.shutil, "which", lambda _: None)
    [row] = check_controls([task], "docker")["tasks"]
    assert (row["status"], row["good"], row["wrong"]) == ("INCONCLUSIVE", "INCONCLUSIVE", "INCONCLUSIVE")
    task.metadata.pop("source")
    [row] = check_controls([task], "docker")["tasks"]
    assert row["status"] == "FAIL" and row["source"] is None


def test_task_fingerprint_mismatch_keeps_metering_and_skips_checker(task, tmp_path, monkeypatch):
    from dokimi.agent_run import adapters, runner

    monkeypatch.setattr(adapters, "_WINDOWS", False)
    monkeypatch.setenv("LITELLM_KEY", "test-route-credential")
    report = {"tasks": [{"task": task.name, "status": "PASS", "task_digest": task_control_digest(task.path)}]}
    monkeypatch.setattr(runner, "check_controls", lambda *args, **kwargs: report)

    def execute(argv, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            return process.Completed(tuple(argv), 0)
        assert argv[0] == "claude", "changed task must not reach the checker"
        (task.path / "modified").write_text("new input", encoding="utf-8")
        trace = b'{"type":"result","total_cost_usd":0.25,"num_turns":1}'
        return process.Completed(tuple(argv), 0, trace)

    data = Run([task], [Agent("claude-code", "m")], Route("litellm", None, None),
               "host", 2, tmp_path / "runs", runner=execute).execute()
    first, second = data["sessions"]
    assert first["reason"] == "task files changed during the session" and first["cost_usd"] == 0.25
    assert second["reason"] == "task files changed after checker controls" and second["cost_usd"] is None


@pytest.mark.parametrize("timed_out_control", ["good", "wrong"])
def test_control_timeout_is_not_a_checker_verdict(task, monkeypatch, timed_out_control):
    from dokimi.agent_run import controls

    oracle = task.solution_dir / "solve.sh"
    oracle.parent.mkdir()
    oracle.write_text("good", encoding="utf-8")
    (task.path / "controls/wrong/solve.sh").write_text("wrong", encoding="utf-8")

    class Docker:
        def run(self, subject, *, output_dir):
            name = (subject.solution_dir / "solve.sh").read_text(encoding="utf-8")
            timed_out = name == timed_out_control
            passed = name == "good" and not timed_out
            return HarnessResult("docker-oracle", subject.name, [], 124 if timed_out else 0, 0, float(passed), passed)

    monkeypatch.setattr(controls.shutil, "which", lambda name: name)
    monkeypatch.setattr(controls, "create_harness", lambda name, **kwargs: Docker())
    [row] = check_controls([task], "docker")["tasks"]
    assert row["status"] == row[timed_out_control] == "INCONCLUSIVE"


def _make_symlink(link, path, *, directory=False):
    try:
        link.symlink_to(path, target_is_directory=directory)
    except (NotImplementedError, OSError):
        pytest.skip("symlinks unavailable")


@pytest.mark.parametrize("read_only", [False, pytest.param(
    True, marks=pytest.mark.skipif(os.name == "nt", reason="requires POSIX directory permissions"),
)])
@pytest.mark.parametrize("alias_root", [False, True], ids=["canonical", "via-parent-link"])
def test_docker_controls_clone_internal_absolute_links(task, monkeypatch, tmp_path, read_only, alias_root):
    from dokimi.agent_run import controls

    named_task = task.path
    if alias_root:
        alias = tmp_path / "alias"
        _make_symlink(alias, task.path.parent, directory=True)
        named_task = alias / task.name
        assert load_task(named_task).path == task.path
    implementation = task.path / "implementation"
    implementation.mkdir()
    oracle = implementation / "solve.sh"
    oracle.write_text("correct solution", encoding="utf-8")
    intermediate = task.path / "oracle-files"
    _make_symlink(intermediate, named_task / implementation.name, directory=True)
    _make_symlink(task.path / "solution", named_task / intermediate.name, directory=True)
    (task.path / "controls/wrong/solve.sh").write_text("plausible wrong", encoding="utf-8")
    verifier = task.path / "verifier-files"
    verifier.mkdir()
    (verifier / "test.sh").write_text("same verifier", encoding="utf-8")
    _make_symlink(task.path / "tests", named_task / verifier.name, directory=True)
    notes = task.path / "fixture-notes"
    notes.mkdir()
    _make_symlink(notes / "description", named_task / "instruction.md")
    original_mode = stat.S_IMODE(notes.stat().st_mode)
    if read_only:
        notes.chmod(0o555)
    expected_mode = stat.S_IMODE(notes.stat().st_mode)
    calls = []

    class Docker:
        def run(self, subject, *, output_dir):
            assert subject.solution_dir.resolve() == subject.path / implementation.name
            assert subject.tests_dir.resolve() == subject.path / verifier.name
            subject_notes = subject.path / notes.name
            assert (subject_notes / "description").resolve() == subject.path / "instruction.md"
            assert stat.S_IMODE(subject_notes.stat().st_mode) == expected_mode
            assert (subject.tests_dir / "test.sh").read_text(encoding="utf-8") == "same verifier"
            text = (subject.solution_dir / "solve.sh").read_text(encoding="utf-8")
            calls.append(text)
            passed = text == "correct solution"
            return HarnessResult("docker-oracle", subject.name, [], 0, 0, float(passed), passed)

    monkeypatch.setattr(controls.shutil, "which", lambda name: name)
    monkeypatch.setattr(controls, "create_harness", lambda name, **kwargs: Docker())
    try:
        before = task_control_digest(task.path)
        [row] = check_controls([task], "docker")["tasks"]

        assert calls == ["correct solution", "plausible wrong"]
        assert (row["status"], row["good"], row["wrong"], row["task_digest"]) == ("PASS", "PASS", "FAIL", before)
        assert task_control_digest(task.path) == before
        assert stat.S_IMODE(notes.stat().st_mode) == expected_mode
        assert oracle.read_text(encoding="utf-8") == "correct solution"
    finally:
        if read_only:
            notes.chmod(original_mode)


def test_checker_control_link_cannot_hide_external_inputs(task):
    checker = task.path / "check.py"
    shared = task.path.parent / "shared-check.py"
    checker.rename(shared)
    _make_symlink(checker, shared)
    [row] = check_controls([task], "host")["tasks"]
    assert row["status"] == "INCONCLUSIVE"
    assert "symbolic link" in row["reason"]



def test_checker_control_rejects_link_that_leaves_and_reenters_task(task):
    checker = task.path / "check.py"
    implementation = task.path / "implementation.py"
    checker.rename(implementation)
    intermediate = task.path.parent / "shared-check.py"
    _make_symlink(intermediate, implementation)
    _make_symlink(checker, intermediate)
    [row] = check_controls([task], "host")["tasks"]
    assert row["status"] == "INCONCLUSIVE"
    assert "symbolic link" in row["reason"]


def test_checker_control_fingerprints_internal_link_contents(task):
    checker = task.path / "check.py"
    implementation = task.path / "implementation.py"
    checker.rename(implementation)
    _make_symlink(checker, implementation.name)
    original = task_control_digest(task.path)
    implementation.write_text("new checker", encoding="utf-8")
    assert original != task_control_digest(task.path)


def _coverage_controls_report(task, path):
    save_artifact("eval_controls", {"mode": "host", "tasks": [
        {"task": task.name, "source": "synthetic", "status": "PASS", "good": "PASS", "wrong": "FAIL",
         "task_digest": task_control_digest(task.path)},
    ], "source_mix": {"real": 0, "modified real": 0, "synthetic": 1}, "mostly_synthetic": True}, path)
    return path


@pytest.mark.parametrize("label", ["alias", "core"])
def test_controlled_coverage_resolves_task_alias(task, tmp_path, label):
    root = tmp_path / "catalog"
    root.mkdir()
    _make_symlink(root / label, task.path, directory=True)
    report = _coverage_controls_report(task, tmp_path / "controls.json")
    labels = read_eval_rows(root)
    approved, controls = _controlled(labels, root, str(report))
    assert approved == {("task", label)}
    assert controls["source_mix"]["synthetic"] == 1



def test_controlled_coverage_matches_aliased_tasks_with_the_same_name(task, tmp_path):
    import shutil

    from dokimi.artifacts import load_artifact

    other = tmp_path / "other" / task.name
    shutil.copytree(task.path, other)
    (other / "instruction.md").write_text("Compute another result.\n", encoding="utf-8")
    catalog = tmp_path / "catalog"
    catalog.mkdir()
    _make_symlink(catalog / "first", task.path, directory=True)
    _make_symlink(catalog / "second", other, directory=True)
    report = _coverage_controls_report(task, tmp_path / "controls.json")
    payload = load_artifact("eval_controls", report)
    payload["tasks"].append({**payload["tasks"][0], "task_digest": task_control_digest(other)})
    payload["source_mix"]["synthetic"] = 2
    save_artifact("eval_controls", payload, report)
    approved, evidence = _controlled(read_eval_rows(catalog), catalog, str(report))
    assert approved == {("task", "first"), ("task", "second")}
    assert evidence["source_mix"]["synthetic"] == 2


def _coverage_argv(task, tmp_path):
    graph = tmp_path / "graph.json"
    graph.write_text(json.dumps({"artifact_name": "fixture", "nodes": [
        {"id": "n1", "text": "Fit", "path_class": "core"},
    ]}), encoding="utf-8")
    report = _coverage_controls_report(task, tmp_path / "controls.json")
    return ["dokimi", "eval", "coverage", str(task.path.parent), "--graph", str(graph),
            "--controls-report", str(report)]


def test_controlled_coverage_only_maps_verified_tasks_and_prints_source_mix(
    task, tmp_path, monkeypatch, capsys, _mapper_answers_n1,
):
    from shutil import copytree

    from dokimi import cli
    from dokimi.llm import FakeAdapter, use_adapter
    from dokimi.novelty.client import LLMClient

    monkeypatch.setattr(LLMClient, "_default_transport", _mapper_answers_n1)
    copytree(task.path, task.path.parent / "unverified")
    monkeypatch.setattr("sys.argv", [*_coverage_argv(task, tmp_path), "--max-calls", "1"])
    with use_adapter(FakeAdapter('{"nodes": ["n1"]}')) as mapper:
        cli.main()

    assert len(mapper.requests) == 1
    output = capsys.readouterr().out
    assert "0 real, 0 modified real, and 1 synthetic" in output
    assert "Excluded evals | 1" in output
    assert "Mostly synthetic | Yes" in output
    assert "Partial:" not in output and "| unverified |" not in output


def test_controlled_coverage_prunes_deleted_tasks_but_keeps_unverified_mappings(task, tmp_path, monkeypatch, capsys):
    from shutil import copytree

    from dokimi import cli
    from dokimi.eval_coverage_map import read_map
    from dokimi.llm import FakeAdapter, use_adapter

    task_root = task.path.parent
    copytree(task.path, task_root / "unverified")
    retired = copytree(task.path, task_root / "retired")
    argv = _coverage_argv(task, tmp_path)
    monkeypatch.setattr("sys.argv", [*argv[:-2], "--set", "unverified=n1", "--set", "retired=n1"])
    with use_adapter(FakeAdapter('{"nodes": ["n1"]}')):
        cli.main()
    capsys.readouterr()
    retired.rename(tmp_path / "retired")

    monkeypatch.setattr("sys.argv", [*argv, "--json"])
    with use_adapter(FakeAdapter()) as mapper:
        cli.main()

    assert mapper.requests == []
    assert json.loads(capsys.readouterr().out)["data"]["mapper"]["removed_entries"] == 1
    assert {e["id"] for e in read_map(tmp_path / "coverage-map.json").values()} == {task.name, "unverified"}


def test_controlled_coverage_saves_explicit_corrections_for_excluded_tasks(task, tmp_path, monkeypatch, capsys):
    from shutil import copytree

    from dokimi import cli
    from dokimi.eval_coverage_map import read_map

    copytree(task.path, task.path.parent / "unverified")
    monkeypatch.setattr("sys.argv", [*_coverage_argv(task, tmp_path), "--set", "unverified=n1", "--json"])
    cli.main()

    payload = json.loads(capsys.readouterr().out)
    assert payload["cost"]["calls"] == 1
    data = payload["data"]
    assert data["controls"]["excluded"] == 1
    assert data["mapper"]["user_confirmed"] == 0
    correction = next(e for e in read_map(tmp_path / "coverage-map.json").values() if e["id"] == "unverified")
    assert correction["confirmed_by"] == "user"
    assert correction["nodes"] == ["n1"]


@pytest.mark.parametrize("sibling", [False, True])
def test_coverage_output_cannot_modify_task_digest(task, tmp_path, monkeypatch, capsys, sibling):
    from dokimi import cli

    before = task_control_digest(task.path)
    out = task.path / "coverage.json"
    if sibling:
        out = tmp_path / "coverage.json"
        _make_symlink(out.with_suffix(".json.rejected"), task.path / "check.py")
    monkeypatch.setattr("sys.argv", [*_coverage_argv(task, tmp_path), "--out", str(out)])
    with pytest.raises(SystemExit, match="2"):
        cli.main()
    assert "outside the task directories" in capsys.readouterr().err
    assert not out.exists() and task_control_digest(task.path) == before



def test_coverage_output_cannot_alias_a_task_file_by_hard_link(task, tmp_path, monkeypatch):
    from dokimi import cli

    checker = task.path / "check.py"
    out = tmp_path / "coverage.json"
    try:
        out.hardlink_to(checker)
    except (NotImplementedError, OSError):
        pytest.skip("hard links unavailable")
    original = checker.read_bytes()
    monkeypatch.setattr("sys.argv", [*_coverage_argv(task, tmp_path), "--out", str(out)])
    with pytest.raises(SystemExit, match="2"):
        cli.main()
    assert checker.read_bytes() == original


def test_controlled_coverage_refuses_an_unreadable_excluded_task(task, tmp_path, monkeypatch, capsys):
    from dokimi import cli

    excluded = task.path.parent / "other"
    excluded.mkdir()
    (excluded / "task.toml").write_text("[metadata\nsource = \n", encoding="utf-8")  # not TOML
    (excluded / "instruction.md").touch()
    monkeypatch.setattr("sys.argv", _coverage_argv(task, tmp_path))
    with pytest.raises(SystemExit, match="2"):
        cli.main()
    assert "unreadable task" in capsys.readouterr().err


@pytest.mark.parametrize("alias", ["hard", "rejected"])
def test_controls_report_output_cannot_alias_a_task_file(task, tmp_path, monkeypatch, alias):
    from dokimi import cli
    from dokimi.agent_run import controls

    checker = task.path / "check.py"
    output = tmp_path / "output" / "eval-controls.json"
    output.parent.mkdir()
    if alias == "hard":
        try:
            output.hardlink_to(checker)
        except (NotImplementedError, OSError):
            pytest.skip("hard links unavailable")
    else:
        _make_symlink(output.with_suffix(".json.rejected"), checker)
    original = checker.read_bytes()

    def unexpected(*args, **kwargs):
        pytest.fail("control output alias was accepted")

    monkeypatch.setattr(controls, "check_controls", unexpected)
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "check", str(task.path), "--controls",
                                     "--out-dir", str(output.parent)])
    with pytest.raises(SystemExit, match="2"):
        cli.main()
    assert checker.read_bytes() == original


def test_eval_check_parser_exposes_self_check_defaults():
    from dokimi import cli

    parser = cli.build_parser()
    check = cli._leaf_at(parser, ["eval", "check"])
    assert check is not None
    options = parser.parse_args(["eval", "check", "source"])
    for name, default in (("docker", "docker"), ("jobs", 1), ("manifest", ".agent-eval/repo-eval.yaml")):
        assert check.get_default(name) == default
        assert getattr(options, name) == default


@pytest.mark.parametrize("option", [
    ["--docker", "/custom/docker"], ["--image", "custom-image"], ["--rebuild-image"],
    ["--warm"], ["--arm", "base"], ["-j", "2"], ["--allow-unsupported"], ["--timeout", "build=120"],
    ["--docker", "docker"], ["-j", "1"], ["--manifest", ".agent-eval/repo-eval.yaml"],
])
def test_controls_reject_self_check_options_before_preparation(task, tmp_path, monkeypatch, capsys, option):
    from dokimi import cli
    from dokimi.agent_run import controls

    def unexpected(*args, **kwargs):
        pytest.fail("self-check option ignored")

    monkeypatch.setattr(controls, "check_controls", unexpected)
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "check", str(task.path), "--controls", "--mode", "docker",
                                     "--out-dir", str(tmp_path / "report"), *option])
    with pytest.raises(SystemExit, match="2"):
        cli.main()
    assert "for the self-check" in capsys.readouterr().err


def test_host_controls_can_prepare_an_agent_install(task):
    import os

    good = task.path / "controls" / "good"
    (good / "control_setup.py").write_text(
        'import sysconfig\nfrom pathlib import Path\n'
        'Path(sysconfig.get_path("purelib"), "test_dokimi_install.py").write_text("answer = 42\\n")\n'
        '(Path.home() / "agent-setup-marker").touch()\n',
        encoding="utf-8",
    )
    python = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    (task.path / "check.py").write_text(
        "import json, subprocess\nfrom pathlib import Path\n"
        f"python = Path('.dokimi-venv/{python}').absolute()\n"
        "if (Path.home() / 'agent-setup-marker').exists():\n"
        "    raise ValueError('agent setup used the checker home')\n"
        "correct = subprocess.run([python, '-c', 'import test_dokimi_install'], check=False).returncode == 0\n"
        "print(json.dumps(dict(correct=correct, integrity=True, no_hallucination=True, "
        "process=dict(friction=12, speed=10, efficiency=10, recovery=8, docs=10))))\n", encoding="utf-8",
    )
    venvs = []

    def runner(argv, **kwargs):
        if list(argv[1:3]) == ["-m", "venv"]:
            venvs.append(list(argv))
        return without_pip(argv, **kwargs)

    [row] = check_controls([task], "host", runner=runner)["tasks"]
    assert (row["status"], row["good"], row["wrong"]) == ("PASS", "PASS", "FAIL")
    # The agent and checker venvs of a control are those of a session: a plain `python -m venv`, which installs
    # pip (#1596 I); the venvs here are made without it, as ensurepip is ~2 s of each.
    assert [argv[:-1] for argv in venvs] == [[sys.executable, "-m", "venv"]] * 4


def test_host_control_setup_uses_task_verifier_timeout(task):
    setup = task.path / "controls" / "good" / "control_setup.py"
    setup.touch()
    task.verifier["timeout_sec"] = 300
    setup_timeouts = []

    def runner(argv, **kwargs):
        if str(argv[-1]).endswith("control_setup.py"):
            setup_timeouts.append(kwargs["timeout"])
        return process.Completed(tuple(argv), 0, b'{"verdict":"INCONCLUSIVE"}')

    check_controls([task], "host", runner=runner)
    assert setup_timeouts == [300]


def test_unrun_controls_report_the_reason_in_session(task, tmp_path):
    task.metadata.pop("source")
    blocked = Run([task], [Agent("codex", "m")], Route("litellm", None, None),
                  "host", 1, tmp_path / "blocked").execute()
    assert blocked["sessions"][0]["reason"] == "checker controls FAIL: missing or invalid metadata.source"


def test_owner_interview_does_not_remove_rejected_sibling_input(tmp_path, monkeypatch, capsys):
    from dokimi import cli

    out = tmp_path / "key.json"
    answers = tmp_path / "key.json.rejected"
    save_artifact("answer_key", {"product": "Fixture", "tasks": ["Diagnose"], "questions": [
        {"id": str(i), "phrasings": ["What?", "How?", "When?"], "answer": "Use fit"} for i in range(10)
    ]}, answers)
    original = answers.read_bytes()
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "tasks", "interview", "--answers", str(answers), "--out", str(out)])
    with pytest.raises(SystemExit, match="2"):
        cli.main()
    assert "would overwrite or remove" in capsys.readouterr().err
    assert answers.read_bytes() == original and not out.exists()


def test_owner_interview_rejects_directory_as_output(tmp_path, monkeypatch, capsys):
    from dokimi import cli

    answers = tmp_path / "answers.json"
    save_artifact("answer_key", {"product": "Fixture", "tasks": ["Diagnose"], "questions": [
        {"id": str(i), "phrasings": ["What?", "How?", "When?"], "answer": "Use fit"} for i in range(10)
    ]}, answers)
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "tasks", "interview", "--answers", str(answers),
                                     "--out", str(tmp_path), "--json"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    captured = capsys.readouterr()
    detail = json.loads(captured.out)["error"]
    assert error.value.code == 2
    assert detail["code"] == "input"
    assert f"--out {tmp_path}" in detail["message"]
    assert "Traceback" not in captured.err


def test_controls_reject_file_as_output_directory(task, tmp_path, monkeypatch, capsys):
    from dokimi import cli
    from dokimi.agent_run import controls

    output = tmp_path / "report"
    output.write_text("keep this file", encoding="utf-8")
    monkeypatch.setattr(controls, "check_controls", lambda *args: {})
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "check", str(task.path), "--controls",
                                     "--out-dir", str(output), "--json"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    captured = capsys.readouterr()
    detail = json.loads(captured.out)["error"]
    assert error.value.code == 2
    assert detail["code"] == "input"
    assert f"--out-dir {output}" in detail["message"]
    assert "Traceback" not in captured.err
    assert output.read_text(encoding="utf-8") == "keep this file"


def test_coverage_map_alone_cannot_modify_a_controlled_task(task, tmp_path, monkeypatch, capsys):
    from dokimi import cli

    before = task_control_digest(task.path)
    sidecar = task.path / "coverage-map.json"
    monkeypatch.setattr("sys.argv", [*_coverage_argv(task, tmp_path), "--map", str(sidecar)])
    with pytest.raises(SystemExit, match="2"):
        cli.main()
    assert "--map must be outside the task directories" in capsys.readouterr().err
    assert not sidecar.exists()
    assert task_control_digest(task.path) == before
