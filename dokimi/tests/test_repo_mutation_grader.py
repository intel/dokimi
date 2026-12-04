# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``dokimi:mutation``: the agent's targets must pass on the pristine library and fail on the seeded mutants."""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from dokimi.repos import grading, mutation_workspace
from dokimi.repos.container import CONTENT_DIR
from dokimi.repos.graders import main, mutation
from dokimi.repos.grading import EvalContext, _run_mutation
from dokimi.repos.manifest import _builtin_problems, parse_manifest
from dokimi.repos.source import WorkTree
from dokimi.repos.workspace import Task
from repo_eval_fixture import FakeRunner, write

PY = sys.executable
MANIFEST = {"schema": "repo_manifest.v1", "id": "toy", "source": {"url": "https://example.invalid/toy"},
            "eval_dir": ".agent-eval", "guidance": {"globs": ["**/AGENTS.md"]},
            "image": {"dockerfile": ".agent-eval/Dockerfile", "network": "none", "env": {}},
            "tasks": ".agent-eval/tasks", "entry_points": {"grade": "python3 {eval_dir}/run.py grade"}}
PKG = "cpp/pkg"
TARGET = f"//{PKG}:test_src"


def _raw(**extra) -> dict:
    return {"id": "t", "family": "test", "base": "", "prompt": "p", "grader": "dokimi:mutation",
            "package": PKG, "oracle_targets": [TARGET], **extra}


def _record(run_dir: Path, **doc) -> None:
    (run_dir / mutation.RECORD).write_text(json.dumps({"problem": None, "why": None, "targets": [TARGET],
                                                       "authored_files": [f"{PKG}/test/t.cpp"],
                                                       "src_modified": [], "n_tests": 1, "diff_lines": 3,
                                                       "mutants": [{"name": "m1"}, {"name": "m2"}],
                                                       **doc}))


def _steps(**rcs) -> dict:
    applies = {label.replace("check-", "apply-", 1): 0 for label, rc in rcs.items()
               if label.startswith("check-") and rc == 0}
    return {label: {"rc": rc, "timed_out": False} for label, rc in {**applies, **rcs}.items()}


def _run_dir(tmp_path: Path, steps: dict | None, log: str = "Executed 2 out of 2 test") -> Path:
    rd = tmp_path / "run"
    (rd / "workspace").mkdir(parents=True)
    (rd / "task.json").write_text(json.dumps(_raw()))
    if steps is not None:
        _record(rd, steps=steps)
    if log is not None:
        (rd / mutation.LOG_DIR).mkdir(exist_ok=True)
        (rd / mutation.LOG_DIR / "baseline.out").write_text(log + "\n")
    return rd


def _flat(doc: dict) -> dict:
    """The repo_grade.v1 result with its metrics and details side by side, as the tests read it."""
    if "metrics" not in doc:
        return doc
    return {**doc["metrics"], **doc.get("details", {}), "pass": doc["pass"], "errors": doc["errors"]}


def _grade(tmp_path: Path, rd: Path) -> dict:
    return _flat(main.grade("mutation", tmp_path, rd))


def test_the_builtin_is_registered_under_its_name():
    from dokimi.repos.graders import NAMES, TASK_PROBLEMS
    assert "mutation" in NAMES and "mutation" in main.GRADERS and "mutation" in main.ORACLES
    assert TASK_PROBLEMS["mutation"] is mutation.task_problems


def test_killed_mutants_over_the_threshold_pass(tmp_path):
    steps = _steps(baseline=0, **{"check-0": 0, "test-0": 3, "revert-0": 0, "check-1": 0, "test-1": 3,
                                  "revert-1": 0})
    doc = _grade(tmp_path, _run_dir(tmp_path, steps))
    assert doc["pass"] is True and doc["kill_rate"] == 1.0 and doc["n_killed"] == 2
    assert doc["targets"] == [TARGET] and doc["baseline_pass"] is True and doc["survived"] == []


def test_a_surviving_mutant_counts_against_the_kill_rate(tmp_path):
    steps = _steps(baseline=0, **{"check-0": 0, "test-0": 3, "revert-0": 0, "check-1": 0, "test-1": 0,
                                  "revert-1": 0})
    doc = _grade(tmp_path, _run_dir(tmp_path, steps))
    assert doc["kill_rate"] == 0.5 and doc["pass"] is False and doc["survived"] == ["m2"]
    assert doc["n_mutants"] == 2


def test_a_build_error_is_not_a_kill_and_not_live(tmp_path):
    steps = _steps(baseline=0, **{"check-0": 0, "test-0": 1, "revert-0": 0, "check-1": 0, "test-1": 3,
                                  "revert-1": 0})
    doc = _grade(tmp_path, _run_dir(tmp_path, steps))
    assert doc["n_build_error"] == 1 and doc["kill_rate"] == 1.0 and doc["pass"] is True


def test_a_patch_that_does_not_apply_is_a_grader_error_not_a_skipped_mutant(tmp_path):
    steps = _steps(baseline=0, **{"check-0": 1, "check-1": 0, "test-1": 3, "revert-1": 0})
    doc = _grade(tmp_path, _run_dir(tmp_path, steps))
    assert doc["pass"] is None and any("m1" in e and "do not apply" in e for e in doc["errors"])


def test_zero_applicable_mutants_never_pass(tmp_path):
    steps = _steps(baseline=0)
    rd = _run_dir(tmp_path, steps)
    _record(rd, steps=steps, mutants=[])
    doc = _grade(tmp_path, rd)
    assert doc["pass"] is not True and doc["n_mutants"] == 0


def test_a_failing_pristine_baseline_fails_and_runs_no_mutant(tmp_path):
    doc = _grade(tmp_path, _run_dir(tmp_path, _steps(baseline=1)))
    assert doc["pass"] is False and doc["baseline_pass"] is False and doc["n_mutants"] == 0
    assert doc["survived"] == [] and doc["why"] == "targets do not pass on the pristine library"


def test_a_baseline_that_ran_no_test_is_not_a_pass(tmp_path):
    doc = _grade(tmp_path, _run_dir(tmp_path, _steps(baseline=0), log="nothing ran"))
    assert doc["pass"] is False and doc["baseline_pass"] is False


def test_a_container_cut_short_is_incomplete_and_fails(tmp_path):
    steps = _steps(baseline=0, **{"check-0": 0, "test-0": 3, "revert-0": 0})
    steps["check-1"] = {"rc": None, "timed_out": True}  # the container was killed while checking m2
    doc = _grade(tmp_path, _run_dir(tmp_path, steps))
    assert doc["incomplete"] is True and doc["pass"] is False


def test_a_reason_the_answer_cannot_be_graded_fails_with_that_reason(tmp_path):
    rd = _run_dir(tmp_path, None)
    _record(rd, why="no targets reported", steps={})
    doc = _grade(tmp_path, rd)
    assert doc["pass"] is False and doc["why"] == "no targets reported"


def test_no_record_is_not_graded(tmp_path):
    doc = _grade(tmp_path, _run_dir(tmp_path, None))
    assert doc["pass"] is None and doc["errors"][0].startswith("ValueError: no mutation.json")


def test_the_answer_is_read_from_its_last_json_block():
    assert mutation.targets_of("x\n```json\n{\"targets\": [\"a\"]}\n```\n") == ["a"]
    assert mutation.targets_of("```json\n{\"targets\": [\"a\"]}\n```\n```json\nnot json\n```") == ["a"]
    assert mutation.targets_of("no block") is None


@pytest.mark.parametrize(("targets", "authored", "why"), [
    (None, ["cpp/pkg/test/t.cpp"], "no targets reported"),
    ([], ["cpp/pkg/test/t.cpp"], "no targets reported"),
    (["//cpp/other:t"], ["cpp/pkg/test/t.cpp"], "targets outside"),
    ([TARGET], [], "no test or BUILD file"),
])
def test_why_not_run(targets, authored, why):
    assert (mutation.why_not_run(targets, _raw(), authored) or "").startswith(why)


def test_task_problems_for_the_mutation_fields():
    assert mutation.task_problems(_raw()) == []
    assert any("oracle_targets" in p for p in mutation.task_problems(_raw(oracle_targets=["x"])))
    assert any("min_kill" in p for p in mutation.task_problems(_raw(min_kill=0)))
    assert any("mutants" in p for p in mutation.task_problems(_raw(mutants=["../p.patch"])))
    assert any("distinct" in p for p in mutation.task_problems(_raw(mutants=["a/./x.patch", "a/x.patch"])))
    assert any("package" in p for p in mutation.task_problems({**_raw(), "package": ""}))


def test_the_oracle_copies_its_tests_and_names_the_targets(tmp_path):
    task_dir = tmp_path / "task"
    write(task_dir, f"oracle/{PKG}/test/ref.cpp", "int x;\n")
    write(task_dir, f"oracle/{PKG}/BUILD.oracle", "cc_test()\n")
    helper = task_dir / f"oracle/{PKG}/test/helper.sh"
    write(task_dir, f"oracle/{PKG}/test/helper.sh", "#!/bin/sh\n")
    helper.chmod(0o755)
    rd = tmp_path / "run"
    (rd / "workspace").mkdir(parents=True)
    answer = mutation.oracle(_raw(), task_dir, rd)
    assert (rd / "workspace" / PKG / "test/ref.cpp").read_text() == "int x;\n"
    assert (rd / "workspace" / PKG / "BUILD").read_text() == "cc_test()\n"  # stored with .oracle, placed without
    assert (rd / "workspace" / PKG / "test/helper.sh").stat().st_mode & 0o111
    assert json.loads(answer.split("```json")[1].split("```")[0]) == {"targets": [TARGET]}


def _ws_with_agent_work(tmp_path: Path) -> tuple[Path, str]:
    """A git work tree at the task base; the agent edited the library and added a test."""
    ws = tmp_path / "run" / "workspace"
    ws.mkdir(parents=True)
    git = ["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    write(ws, f"{PKG}/src.txt", "good\n")
    write(ws, ".gitignore", "*.ignored\nbazel-bin\n")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "base"], check=True)
    base = subprocess.run(["git", "-C", str(ws), "rev-parse", "HEAD"], check=True, capture_output=True,
                          text=True).stdout.strip()
    write(ws.parent, "meta.json", json.dumps({"start_sha": base}))
    write(ws, f"{PKG}/src.txt", "edited by the agent\n")  # a library edit: restored to base for the run
    write(ws, f"{PKG}/test/t.cpp", "TEST(a, b) {}\n")
    return ws, base


FAKE_BAZEL = """import pathlib, sys
text = pathlib.Path("cpp/pkg/src.txt").read_text()
if "bad" in text:
    print("FAILED"); sys.exit(3)
print("Executed 1 out of 1 test"); sys.exit(0)
"""


def test_the_library_is_restored_for_the_run_and_the_agent_tree_is_put_back(tmp_path, monkeypatch):
    ws, base = _ws_with_agent_work(tmp_path)
    (ws / PKG / "test/t.cpp").rename(ws / PKG / "widget_test.cc")
    content = tmp_path / "content"
    task_dir = content / "t"
    write(task_dir, "fake_bazel.py", FAKE_BAZEL)
    # the seeded bug: src.txt "good" -> "bad", against the base the workspace is restored to
    write(task_dir, "mutants/m1.patch", f"--- a/{PKG}/src.txt\n+++ b/{PKG}/src.txt\n@@ -1 +1 @@\n-good\n+bad\n")
    monkeypatch.setattr(grading, "MUTATION_BAZEL", [PY, str(task_dir / "fake_bazel.py")])
    rd = ws.parent
    task = Task(id="t", raw={**_raw(), "base": base, "min_kill": 1.0}, dir=task_dir)
    write(rd, "answer.txt", "```json\n" + json.dumps({"targets": [TARGET]}) + "\n```\n")
    ctx = EvalContext(manifest=parse_manifest(MANIFEST), git_dir=tmp_path, content_dir=content, image="img",
                      runner=FakeRunner())
    _run_mutation(ctx, task, rd, "none", None)
    record = json.loads((rd / mutation.RECORD).read_text())
    assert record["why"] is None and record["src_modified"] == [f"{PKG}/src.txt"]
    assert record["steps"]["baseline"]["rc"] == 0  # the pristine library passes the targets
    assert record["steps"]["test-0"]["rc"] == 3  # the seeded bug is caught
    assert (ws / f"{PKG}/src.txt").read_text() == "edited by the agent\n"  # the agent's version is back
    assert (ws / f"{PKG}/widget_test.cc").is_file()
    (rd / "task.json").write_text(json.dumps(task.raw))
    doc = _flat(main.grade("mutation", tmp_path, rd))
    assert doc["pass"] is True and doc["kill_rate"] == 1.0 and doc["n_tests"] == 1


def test_a_kill_rate_under_the_threshold_is_not_rounded_up_to_it(tmp_path):
    # 599 of 999 live mutants is 0.5996: below min_kill 0.6, so the grade does not pass.
    names = [f"m{i}" for i in range(999)]
    steps = _steps(baseline=0)
    for i in range(len(names)):
        steps[f"check-{i}"] = {"rc": 0, "timed_out": False}
        steps[f"apply-{i}"] = steps[f"revert-{i}"] = {"rc": 0, "timed_out": False}
        steps[f"test-{i}"] = {"rc": 3 if i < 599 else 0, "timed_out": False}
    rd = _run_dir(tmp_path, None)
    _record(rd, steps=steps, mutants=[{"name": n} for n in names])
    doc = _grade(tmp_path, rd)
    assert doc["kill_rate"] == 0.6 and doc["n_killed"] == 599 and doc["pass"] is False


def test_a_symbolic_link_in_the_agents_tree_is_refused_and_no_host_file_is_read(tmp_path, monkeypatch):
    ws, base = _ws_with_agent_work(tmp_path)
    secret = tmp_path / "host-secret.txt"
    secret.write_text("host-only content\n")
    (ws / f"{PKG}/src.txt").unlink()
    (ws / f"{PKG}/src.txt").symlink_to(secret)  # the agent's library file is a link to a file outside the tree
    content = tmp_path / "content"
    task_dir = content / "t"
    write(task_dir, "mutants/m1.patch", f"--- a/{PKG}/src.txt\n+++ b/{PKG}/src.txt\n@@ -1 +1 @@\n-good\n+bad\n")
    monkeypatch.setattr(grading, "MUTATION_BAZEL", [PY, str(task_dir / "fake_bazel.py")])
    rd = ws.parent
    task = Task(id="t", raw={**_raw(), "base": base, "min_kill": 1.0}, dir=task_dir)
    write(rd, "answer.txt", "```json\n" + json.dumps({"targets": [TARGET]}) + "\n```\n")
    ctx = EvalContext(manifest=parse_manifest(MANIFEST), git_dir=tmp_path, content_dir=content, image="img",
                      runner=FakeRunner())
    _run_mutation(ctx, task, rd, "none", None)
    record = json.loads((rd / mutation.RECORD).read_text())
    assert record["why"] and "symbolic link" in record["why"] and record["steps"] == {}
    assert "host-only" not in (rd / mutation.RECORD).read_text()
    assert (ws / f"{PKG}/src.txt").is_symlink()  # the agent's tree is left as it was


def test_a_symbolic_link_authored_test_is_refused_without_being_read(tmp_path, monkeypatch):
    ws, base = _ws_with_agent_work(tmp_path)
    secret = tmp_path / "host-test.cpp"
    secret.write_text("TEST(x, y) {}\nTEST(x, z) {}\n")
    (ws / f"{PKG}/test/t.cpp").unlink()
    (ws / f"{PKG}/test/t.cpp").symlink_to(secret)  # an authored test that is a link to a host file
    content = tmp_path / "content"
    task_dir = content / "t"
    write(task_dir, "mutants/m1.patch", f"--- a/{PKG}/src.txt\n+++ b/{PKG}/src.txt\n@@ -1 +1 @@\n-good\n+bad\n")
    monkeypatch.setattr(grading, "MUTATION_BAZEL", [PY, str(task_dir / "fake_bazel.py")])
    rd = ws.parent
    task = Task(id="t", raw={**_raw(), "base": base, "min_kill": 1.0}, dir=task_dir)
    write(rd, "answer.txt", "```json\n" + json.dumps({"targets": [TARGET]}) + "\n```\n")
    ctx = EvalContext(manifest=parse_manifest(MANIFEST), git_dir=tmp_path, content_dir=content, image="img",
                      runner=FakeRunner())
    _run_mutation(ctx, task, rd, "none", None)
    record = json.loads((rd / mutation.RECORD).read_text())
    assert record["why"] and "symbolic link" in record["why"]
    assert record["n_tests"] == 0  # the link is not followed to count the host file's tests


def test_a_test_under_a_linked_directory_is_refused_without_being_read(tmp_path, monkeypatch):
    ws = tmp_path / "run" / "workspace"
    ws.mkdir(parents=True)
    git = ["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    write(ws, f"{PKG}/src.txt", "good\n")
    write(ws, f"{PKG}/test/t.cpp", "TEST(a, b) {}\n")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "base"], check=True)
    base = subprocess.run(["git", "-C", str(ws), "rev-parse", "HEAD"], check=True, capture_output=True,
                          text=True).stdout.strip()
    write(ws.parent, "meta.json", json.dumps({"start_sha": base}))
    host = tmp_path / "host"  # a directory outside the tree, reached through the agent's link
    write(host, "t.cpp", "TEST(x, y) {}\nTEST(x, z) {}\n")
    subprocess.run(["rm", "-r", str(ws / PKG / "test")], check=True)
    (ws / PKG / "test").symlink_to(host)
    content = tmp_path / "content"
    task_dir = content / "t"
    write(task_dir, "mutants/m1.patch", f"--- a/{PKG}/src.txt\n+++ b/{PKG}/src.txt\n@@ -1 +1 @@\n-good\n+bad\n")
    monkeypatch.setattr(grading, "MUTATION_BAZEL", [PY, str(task_dir / "fake_bazel.py")])
    rd = ws.parent
    task = Task(id="t", raw={**_raw(), "base": base, "min_kill": 1.0}, dir=task_dir)
    write(rd, "answer.txt", "```json\n" + json.dumps({"targets": [TARGET]}) + "\n```\n")
    ctx = EvalContext(manifest=parse_manifest(MANIFEST), git_dir=tmp_path, content_dir=content, image="img",
                      runner=FakeRunner())
    _run_mutation(ctx, task, rd, "none", None)
    record = json.loads((rd / mutation.RECORD).read_text())
    assert record["why"] and "symbolic link" in record["why"]
    assert record["n_tests"] == 0  # the file behind the linked directory is not read


@pytest.mark.parametrize("rel", ["cpp/pkg/widget_test.cc", "cpp/pkg/tests/more.cpp"])
def test_cpp_test_paths_are_recognized(rel):
    assert mutation.is_test_file(rel)


def test_mutation_uses_snapshot_metadata_and_a_disposable_tree(tmp_path, monkeypatch):
    ws, _ = _ws_with_agent_work(tmp_path)
    git = ["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t"]
    write(ws, f"{PKG}/src.txt", "good\n")
    write(ws, f"{PKG}/source file.txt", "pristine\n")
    subprocess.run([*git, "add", f"{PKG}/source file.txt"], check=True)
    subprocess.run([*git, "commit", "-qm", "snapshot"], check=True)
    start = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    write(ws.parent, "meta.json", json.dumps({"start_sha": start}))
    write(ws, f"{PKG}/source file.txt", "agent source\n")
    write(ws, f"{PKG}/config.ignored", "agent generated source\n")
    (ws / "bazel-bin").symlink_to(".bazel-local-output", target_is_directory=True)
    content = tmp_path / "content"
    task_dir = content / "t"
    write(task_dir, "mutants/m1.patch", f"--- a/{PKG}/src.txt\n+++ b/{PKG}/src.txt\n@@ -1 +1 @@\n-good\n+bad\n")
    write(tmp_path, "fake_bazel.py", """import pathlib
assert not pathlib.Path('.git').exists()
assert pathlib.Path('cpp/pkg/source file.txt').read_text() == 'pristine\\n'
assert not pathlib.Path('cpp/pkg/config.ignored').exists()
assert not pathlib.Path('bazel-bin').is_symlink()
""" + FAKE_BAZEL)
    monkeypatch.setattr(grading, "MUTATION_BAZEL", [PY, str(tmp_path / "fake_bazel.py")])
    rd = ws.parent
    task = Task(id="t", raw=_raw(base="a" * 40), dir=task_dir)
    write(rd, "answer.txt", "```json\n" + json.dumps({"targets": [TARGET]}) + "\n```\n")
    runner = FakeRunner()
    ctx = EvalContext(manifest=parse_manifest(MANIFEST), git_dir=tmp_path, content_dir=content, image="img", runner=runner)
    _run_mutation(ctx, task, rd, "none", None)
    record = json.loads((rd / mutation.RECORD).read_text())
    assert record["steps"]["baseline"]["rc"] == 0 and record["steps"]["test-0"]["rc"] == 3
    assert record["src_modified"] == [f"{PKG}/source file.txt"]
    assert all(m.container != CONTENT_DIR and m.host != rd for m in runner.specs[0].mounts)
    assert (ws / f"{PKG}/source file.txt").read_text() == "agent source\n"
    assert (ws / f"{PKG}/config.ignored").is_file()
    assert (ws / "bazel-bin").is_symlink()
    assert (ws / ".git").is_dir()


@pytest.mark.parametrize(("transition", "rc", "timed_out"), [
    ("apply-0", 1, False), ("apply-0", None, True), ("revert-0", 1, False), ("revert-0", 124, True),
])
def test_a_failed_patch_transition_cannot_pass(tmp_path, transition, rc, timed_out):
    steps = _steps(baseline=0, **{"check-0": 0, "apply-0": 0, "test-0": 3, "revert-0": 0})
    steps[transition] = {"rc": rc, "timed_out": timed_out}
    rd = _run_dir(tmp_path, None)
    _record(rd, steps=steps, mutants=[{"name": "m1"}])
    doc = _grade(tmp_path, rd)
    assert doc["incomplete"] is True and doc["pass"] is False


@pytest.mark.parametrize(("failure", "labels"), [
    ("check-0", ["check-0"]),
    ("apply-0", ["check-0", "apply-0"]),
    ("revert-0", ["check-0", "apply-0", "test-0", "revert-0"]),
])
def test_the_runner_stops_after_a_failed_transition(failure, labels):
    seen = []

    def step(label, argv, *, input=None):
        seen.append(label)
        return 1 if label == failure else 0

    @contextlib.contextmanager
    def trial_steps(_label):
        yield step

    grading._run_mutants(trial_steps, [("one.patch", b"first"), ("two.patch", b"second")], ["bazel", "test"])
    assert seen == labels


def test_mutants_with_the_same_basename_are_counted_separately(tmp_path, monkeypatch):
    ws, base = _ws_with_agent_work(tmp_path)
    task_dir = tmp_path / "content/t"
    first, second = "mutants/a/bug.patch", "mutants/b/bug.patch"
    for rel, replacement in [(first, "okay"), (second, "bad")]:
        write(task_dir, rel, f"--- a/{PKG}/src.txt\n+++ b/{PKG}/src.txt\n@@ -1 +1 @@\n-good\n+{replacement}\n")
    write(tmp_path, "fake_bazel.py", FAKE_BAZEL)
    monkeypatch.setattr(grading, "MUTATION_BAZEL", [PY, str(tmp_path / "fake_bazel.py")])
    rd = ws.parent
    task = Task(id="t", raw=_raw(base=base, mutants=[first, second]), dir=task_dir)
    write(rd, "answer.txt", "```json\n" + json.dumps({"targets": [TARGET]}) + "\n```\n")
    write(rd, "task.json", json.dumps(task.raw))
    ctx = EvalContext(manifest=parse_manifest(MANIFEST), git_dir=tmp_path, content_dir=task_dir.parent,
                      image="img", runner=FakeRunner())
    _run_mutation(ctx, task, rd, "none", None)
    doc = _grade(tmp_path, rd)
    assert doc["kill_rate"] == 0.5 and doc["n_mutants"] == 2 and doc["pass"] is False
    assert doc["survived"] == [first]


def test_eval_check_requires_mutants_and_oracle_files(tmp_path):
    tree = WorkTree(tmp_path)
    problems = _builtin_problems(tree, "t", _raw(), "mutation")
    assert problems == ["no mutant patch files", "no oracle/ directory with reference files"]
    write(tmp_path, "t/mutants/a.patch", "patch\n")
    write(tmp_path, f"t/oracle/{PKG}/test/ref.cpp", "TEST(a, b) {}\n")
    tree = WorkTree(tmp_path)
    assert not _builtin_problems(tree, "t", _raw(), "mutation")
    assert _builtin_problems(tree, "t", _raw(mutants=["mutants/missing.patch"]), "mutation") == [
        "mutant patch file does not exist: mutants/missing.patch"]


def test_a_missing_mutant_set_is_a_task_error_before_any_session(tmp_path):
    ws, base = _ws_with_agent_work(tmp_path)
    task = Task(id="t", raw=_raw(base=base), dir=tmp_path / "content/t")
    runner = FakeRunner()
    ctx = EvalContext(manifest=parse_manifest(MANIFEST), git_dir=tmp_path, content_dir=task.dir.parent,
                      image="img", runner=runner)
    with pytest.raises(grading.ContainerError, match="no mutant patch files"):
        _run_mutation(ctx, task, ws.parent, "none", None)
    assert not runner.specs


def test_mutant_output_cannot_change_the_next_mutants_trial(tmp_path, monkeypatch):
    ws, base = _ws_with_agent_work(tmp_path)
    task_dir = tmp_path / "content/t"
    for index, replacement in enumerate(["first", "second"]):
        write(task_dir, f"mutants/m{index}.patch",
              f"--- a/{PKG}/src.txt\n+++ b/{PKG}/src.txt\n@@ -1 +1 @@\n-good\n+{replacement}\n")
    write(tmp_path, "fake_bazel.py", """from pathlib import Path
import sys
seed = Path('cpp/pkg/src.txt').read_text().strip()
residue = Path('cpp/pkg/residue.txt')
if seed == 'first':
    residue.write_text('left by a test')
    sys.exit(3)
if seed == 'second' and residue.exists():
    sys.exit(3)
print('Executed 1 out of 1 test')
""")
    monkeypatch.setattr(grading, "MUTATION_BAZEL", [PY, str(tmp_path / "fake_bazel.py")])
    rd = ws.parent
    task = Task(id="t", raw=_raw(base=base), dir=task_dir)
    write(rd, "answer.txt", "```json\n" + json.dumps({"targets": [TARGET]}) + "\n```\n")
    ctx = EvalContext(manifest=parse_manifest(MANIFEST), git_dir=tmp_path, content_dir=task_dir.parent,
                      image="img", runner=FakeRunner())
    _run_mutation(ctx, task, rd, "none", None)
    steps = json.loads((rd / mutation.RECORD).read_text())["steps"]
    assert steps["test-0"]["rc"] == 3 and steps["test-1"]["rc"] == 0


@pytest.mark.parametrize("new_is_dir", [False, True])
@pytest.mark.parametrize("nested", [False, True])
def test_an_authored_path_can_change_between_a_file_and_directory(tmp_path, new_is_dir, nested):
    src, trial = tmp_path / "workspace", tmp_path / "trial"
    old = f"{PKG}/tests/fixture"
    child = old + ("/nested" if nested else "") + "/example.txt"
    new, removed = (child, old) if new_is_dir else (old, child)
    write(src, new, "new test fixture")
    write(trial, removed, "old test fixture")
    mutation_workspace.overlay_authored(src, trial, [old, child])
    assert (trial / new).read_text() == "new test fixture"
    assert not (trial / removed).is_file()


def test_mutation_refuses_a_workspace_link_before_setting_git_config_aside(tmp_path):
    outside = tmp_path / "outside"
    write(outside, ".git/config", "[core]\n\tfilemode = true\n")
    run = tmp_path / "run"
    run.mkdir()
    (run / "workspace").symlink_to(outside, target_is_directory=True)
    task = Task(id="t", raw=_raw(base="a" * 40), dir=tmp_path / "content/t")
    ctx = EvalContext(manifest=parse_manifest(MANIFEST), git_dir=tmp_path, content_dir=task.dir.parent,
                      image="img", runner=FakeRunner())
    with pytest.raises(grading.ContainerError, match="mutation workspace is a symbolic link"):
        grading.run_entry(ctx, "grade", task, run, "none")
    assert (outside / ".git/config").read_text() == "[core]\n\tfilemode = true\n"
    assert not (run / grading.AGENT_GIT).exists()


def test_mutation_drops_submitted_git_attributes_before_checking_out_the_start_tree(tmp_path):
    ws, start = _ws_with_agent_work(tmp_path)
    write(ws, ".git/info/attributes", f"{PKG}/src.txt text eol=crlf\n")
    grading._set_git_config_aside(ws.parent, include_info=True)
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    grading.checkout_tree(ws / ".git", start, snapshot)
    assert (snapshot / PKG / "src.txt").read_bytes() == b"good\n"
    assert (ws.parent / grading.AGENT_GIT / "info" / "attributes").is_file()


def test_a_test_directory_may_not_replace_a_starting_library_file(tmp_path):
    src, trial = tmp_path / "submission", tmp_path / "trial"
    lib = f"{PKG}/library-file"
    test = lib + "/widget_test.cc"
    write(src, test, "test\n")
    write(trial, lib, "library\n")
    with pytest.raises(grading.ContainerError, match="conflicts with the starting library"):
        mutation_workspace.overlay_authored(src, trial, [test])
    assert (trial / lib).read_text() == "library\n"


def test_a_mutation_image_without_git_gets_a_dependency_error():
    @contextlib.contextmanager
    def trial_steps(_label):
        yield lambda *args, **kwargs: 127

    with pytest.raises(grading.ContainerError, match="needs git on PATH"):
        grading._run_mutants(trial_steps, [("one.patch", b"patch")], ["bazel", "test"])


def test_a_failed_mutation_session_preserves_its_step_output(tmp_path):
    class BrokenSessionRunner(FakeRunner):
        def _host_process(self, spec, argv, stdout, stderr, timeout_s, input=None):
            stderr.write_text("step died\n")
            raise grading.DockerError("the test session stopped")

    ws, base = _ws_with_agent_work(tmp_path)
    rd = ws.parent
    task_dir = tmp_path / "content/t"
    write(task_dir, "mutants/m1.patch", "unused by the failing baseline\n")
    write(rd, "answer.txt", "```json\n" + json.dumps({"targets": [TARGET]}) + "\n```\n")
    task = Task(id="t", raw=_raw(base=base), dir=task_dir)
    ctx = EvalContext(manifest=parse_manifest(MANIFEST), git_dir=tmp_path, content_dir=task.dir.parent,
                      image="img", runner=BrokenSessionRunner())
    with pytest.raises(grading.DockerError, match="the test session stopped"):
        _run_mutation(ctx, task, rd, "none", None)
    assert (rd / mutation.LOG_DIR / "baseline.err").read_text() == "step died\n"
