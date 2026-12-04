# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``dokimi:mutation``: the agent's tests must pass on the pristine library and fail on seeded bugs (contract §4.5).

task.json: ``package`` (a package, or a list of them, the agent's targets must live in), ``oracle_targets`` (the
reference tests' Bazel targets, in ``oracle/<repo path>``; a ``BUILD.oracle`` is stored as ``BUILD``), ``mutants``
(patch files relative to the task directory; default ``mutants/*.patch``), ``min_kill`` (default 0.6).

The agent's final answer ends with ```` ```json {"targets": ["//<package>:<test>", ...]} ```` ````. Library sources
(anything that is neither a test file nor a BUILD or ``.bzl`` file) are restored from the task base, or removed if the
agent added them, in a disposable workspace made from ``meta.json.start_sha``. The host sets up the workspace and
runs the baseline and every mutant in separate sandbox sessions of gated steps
(:func:`dokimi.repos.grading._run_mutation`);
this module reads the record. A mutant is killed when its test run exits 3, a build error when it exits other than
0 or 3, and a declared mutant that does not apply (``git apply --check`` fails) is a grader error: the task is broken.
``kill_rate`` is over the mutants that built.

The format of ``answer.txt`` is not graded beyond its targets. Standard library only, Python 3.8.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any, Callable, Iterable

# Bump when a result for the same inputs changes (a metric or ``pass``).
VERSION = "1"
RECORD = "mutation.json"  # run dir: what the host ran, written by the framework
LOG_DIR = "mutation"  # run dir: the stdout and stderr of each step
DEFAULT_MIN_KILL = 0.6
TEST_MACRO = re.compile(r"^\s*(?:TEST|TEST_M|TEST_CASE\w*|TEMPLATE_\w*TEST\w*)\s*\(", re.M)
LABEL = re.compile(r"^//([A-Za-z0-9_/.-]+):([A-Za-z0-9_.-]+)$")


def packages(raw: dict[str, Any]) -> list[str]:
    p = raw["package"]
    return [p] if isinstance(p, str) else list(p)


def is_test_file(path: str) -> bool:
    return bool({"test", "tests"} & set(Path(path).parts[:-1])) or path.endswith(("_test.cpp", "_test.cc"))


def is_build_file(path: str) -> bool:
    return Path(path).name in ("BUILD", "BUILD.bazel") or path.endswith(".bzl")


def count_tests(text: str) -> int:
    return len(TEST_MACRO.findall(text))


def targets_of(answer: str) -> list[str] | None:
    """``targets`` of the last parseable ```json block of the answer; ``None`` when there is none."""
    for block in reversed(re.findall(r"```json\s*(.*?)```", answer or "", re.S)):
        try:
            doc = json.loads(block)
        except ValueError:
            continue
        if isinstance(doc, dict):
            return doc.get("targets")
    return None


def why_not_run(targets: object, raw: dict[str, Any], authored: list[str]) -> str | None:
    """Why the agent's answer cannot be graded by mutation, or ``None`` when it can."""
    if not isinstance(targets, list) or not targets or not all(isinstance(x, str) for x in targets):
        return "no targets reported"
    pkgs = packages(raw)
    bad = [x for x in targets if not ((m := LABEL.match(x)) and m.group(1) in pkgs)]
    if bad:
        return f"targets outside {pkgs} or malformed: {bad}"
    if not authored:
        return "no test or BUILD file added/changed in the package"
    return None


def task_problems(raw: dict[str, Any]) -> list[str]:
    """Problems with a ``dokimi:mutation`` task's own fields (checked by ``eval check``, and before any grade)."""
    problems = []
    pkg = raw.get("package")
    if not (isinstance(pkg, str) and pkg) and not (isinstance(pkg, list) and pkg and all(
            isinstance(p, str) and p for p in pkg)):
        problems.append("package must be a package path or a non-empty list of them")
    targets = raw.get("oracle_targets")
    if not isinstance(targets, list) or not targets or not all(
            isinstance(t, str) and LABEL.match(t) for t in targets):
        problems.append("oracle_targets must be a non-empty list of //package:target labels")
    mk = raw.get("min_kill", DEFAULT_MIN_KILL)
    if isinstance(mk, bool) or not isinstance(mk, (int, float)) or not 0 < mk <= 1:
        problems.append("min_kill must be a number in (0, 1]")
    mutants = raw.get("mutants")
    if mutants is not None and (not isinstance(mutants, list) or not mutants or not all(
            isinstance(m, str) and m and "\0" not in m and not m.startswith("/")
            and Path(m).parts and ".." not in Path(m).parts for m in mutants)):
        problems.append("mutants must be a non-empty list of task-relative patch files")
    elif mutants is not None and len({Path(m) for m in mutants}) != len(mutants):
        problems.append("mutants must name distinct patch files")
    return problems


def file_problems(raw: dict[str, Any], relative_files: Iterable[str], has_file: Callable[[str], bool]) -> list[str]:
    """Missing inputs in an otherwise valid task, as read by ``eval check`` from a repository snapshot."""
    paths = list(relative_files)
    declared = raw.get("mutants")
    mutants = [Path(path).as_posix() for path in declared] if declared else [
        path for path in paths if path.startswith("mutants/") and path.count("/") == 1 and path.endswith(".patch")]
    problems = [f"mutant patch file does not exist: {path}" for path in mutants if not has_file(path)]
    if not mutants:
        problems.append("no mutant patch files")
    if not any(path.startswith("oracle/") and has_file(path) for path in paths):
        problems.append("no oracle/ directory with reference files")
    return problems


def _record(run_dir: Path) -> dict[str, Any]:
    path = run_dir / RECORD
    if not path.is_file():
        raise ValueError(f"no {RECORD}: the mutation run did not record")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError(f"{RECORD} is not an object")
    if doc.get("problem"):
        raise ValueError(str(doc["problem"]))
    return doc


def _executed(run_dir: Path, label: str) -> int:
    """``Executed N out of M test`` in the output of step ``label``; 0 when there is none."""
    for suffix in (".out", ".err"):
        path = run_dir / LOG_DIR / f"{label}{suffix}"
        if path.is_file():
            m = re.search(r"Executed (\d+) out of (\d+) test", path.read_text(encoding="utf-8", errors="replace"))
            if m:
                return int(m.group(1))
    return 0


def _rc(steps: dict[str, Any], label: str) -> int | None:
    entry = steps.get(label)
    return entry.get("rc") if isinstance(entry, dict) and entry.get("timed_out") is not True else None


def grade(task: dict[str, Any], task_dir: Path, answer: str, run_dir: Path | None = None) -> dict[str, Any]:
    """The mutation run recorded in ``run_dir``, as the grader's result dict."""
    del task_dir, answer  # the record is the subject; the answer's targets were checked by the host
    problems = task_problems(task)
    if problems:
        raise ValueError("; ".join(problems))
    rd = Path(run_dir or "/eval/run")
    rec = _record(rd)
    min_kill = task.get("min_kill", DEFAULT_MIN_KILL)
    base = {"targets": rec.get("targets"), "authored_files": rec.get("authored_files", []),
            "src_modified": rec.get("src_modified", []), "n_tests": rec.get("n_tests", 0),
            "diff_lines": rec.get("diff_lines", 0)}
    if rec.get("why"):
        return _result(False, {"baseline_pass": False, "kill_rate": 0.0, "n_mutants": 0, "n_killed": 0,
                               "n_build_error": 0, "n_apply_error": 0, "incomplete": False, **base},
                       {"why": rec["why"], **base})
    steps = rec.get("steps") or {}
    baseline_rc = _rc(steps, "baseline")
    baseline_pass = baseline_rc == 0 and _executed(rd, "baseline") > 0
    mutants: dict[str, dict[str, Any]] = {}
    incomplete = baseline_rc is None
    if baseline_pass:  # a mutant runs only on a pristine library whose targets pass
        for i, m in enumerate(rec.get("mutants") or []):
            name = m["name"]
            check = _rc(steps, f"check-{i}")
            if check is not None and check != 0:  # the patch does not apply to this tree
                mutants[name] = {"apply_error": True, "killed": False, "build_error": False}
                continue
            mrc = _rc(steps, f"test-{i}")
            if (check is None or _rc(steps, f"apply-{i}") != 0 or mrc is None
                    or _rc(steps, f"revert-{i}") != 0):
                mutants[name] = {"apply_error": False, "killed": False, "build_error": False, "unfinished": True}
                incomplete = True
                continue
            mutants[name] = {"rc": mrc, "killed": mrc == 3, "build_error": mrc not in (0, 3),
                             "apply_error": False}
    broken = sorted(name for name, m in mutants.items() if m["apply_error"])
    if broken:  # a declared mutant that does not apply is a broken task: an error, not a mutant the grade skips
        raise ValueError(f"{len(broken)} declared mutant(s) do not apply to the pristine library: " + ", ".join(broken))
    live = [m for m in mutants.values() if not m["build_error"] and not m["apply_error"] and not m.get("unfinished")]
    exact = sum(m["killed"] for m in live) / len(live) if live else 0.0
    kill_rate = round(exact, 3)
    metrics = {"baseline_pass": baseline_pass, "kill_rate": kill_rate, "n_mutants": len(mutants),
               "n_killed": sum(m["killed"] for m in live), "n_build_error": sum(m["build_error"] for m in mutants.values()),
               "n_apply_error": sum(m["apply_error"] for m in mutants.values()), "incomplete": incomplete, **base}
    details = {"mutants": mutants, "survived": sorted(k for k, m in mutants.items()
                                                      if not m["killed"] and not m["build_error"]
                                                      and not m["apply_error"] and not m.get("unfinished"))}
    if not baseline_pass:
        details["why"] = "targets do not pass on the pristine library"
    # the rounded rate is for the report only; a grade with no applicable mutant never passes, whatever min_kill is
    passed = baseline_pass and bool(live) and not incomplete and exact >= min_kill
    return _result(passed, metrics, details)


def _result(passed: bool, metrics: dict[str, Any], details: dict[str, Any]) -> dict[str, Any]:
    return {"pass": passed, **metrics, **details}


def oracle(task: dict[str, Any], task_dir: Path, run_dir: Path | None = None) -> str:
    """The reference tests: ``oracle/<repo path>`` copied into the workspace (``*.oracle`` stored without the suffix),
    and the answer that names ``oracle_targets``."""
    problems = task_problems(task)
    if problems:
        raise ValueError("; ".join(problems))
    src = task_dir / "oracle"
    if not src.is_dir():
        raise ValueError("the task has no oracle/ directory")
    ws = Path(run_dir or "/eval/run") / "workspace"
    for f in src.rglob("*"):
        if f.is_file():
            rel = f.relative_to(src)
            dst = ws / (rel.with_suffix("") if rel.suffix == ".oracle" else rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(f, dst)
    return "```json\n" + json.dumps({"targets": task["oracle_targets"]}) + "\n```"


GRADERS = {"mutation": grade}
ORACLES = {"mutation": oracle}
