#!/usr/bin/env python
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Hold the release gate to .github/release-gate.yml: nothing in CI escapes it.

    python scripts/check_release_gate.py check                     # every PR (ci.yml, static)
    python scripts/check_release_gate.py verdict --jobs jobs.json  # the last job of each gate run

``check`` fails when a workflow file is neither called by gate.yml with ``release: true`` nor
excluded with a reason, when a gate workflow takes no ``release`` input, when a skipped or required
job names nothing, or when the list names a file or job that no longer exists.

``verdict`` reads the run's jobs of every attempt as the GitHub API lists them (``[{"name", "conclusion",
"run_attempt"}, ...]``), each at its newest attempt,
and fails unless every job of every gate workflow passed (bar ``skipped_in_release``), every
``required`` name and ``computed_legs`` leg passed, and nothing failed or was cancelled. A job skipped by a condition counts
as a pass on GitHub, which is how a leg could escape without this.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
CONFIG = ROOT / ".github" / "release-gate.yml"
GATE = "gate.yml"
VERDICT_JOB = "Release gate verdict"
_EXPR = re.compile(r"\$\{\{.*?\}\}")
_PASSED = {"success"}


@dataclass(frozen=True)
class Job:
    workflow: str
    id: str
    pattern: re.Pattern[str]
    calls: bool   # a `uses:` job: its own jobs are named after it, one level down
    prefix: str = ""   # the name up to its first expression, to match a name GitHub cut at 100 characters

    def matches(self, name: str) -> bool:
        """Whether ``name`` (one segment of a listed job name) is this job, a cut ``...`` name included."""
        if self.pattern.match(name):
            return True
        if name.endswith("...") and self.prefix:
            visible = name[:-3]
            return self.prefix.startswith(visible) or visible.startswith(self.prefix)
        return False


def load(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: not a mapping")
    return data


def triggers(workflow: dict[str, Any]) -> dict[str, Any]:
    """The ``on:`` mapping (PyYAML reads the bare key ``on`` as True)."""
    on = workflow.get("on", workflow.get(True))
    if isinstance(on, str):
        return {on: None}
    if isinstance(on, list):
        return dict.fromkeys(on)
    return on or {}


def name_pattern(job_id: str, job: dict[str, Any]) -> re.Pattern[str]:
    """The names GitHub gives the job: its ``name`` with each expression as a wildcard, else its id; a matrix job
    whose name holds no matrix value gets the values appended in parentheses, as ``Tests (seed) (1)``."""
    name = job.get("name")
    suffix = r"( \(.*\))?" if "matrix" in (job.get("strategy") or {}) else ""
    if isinstance(name, str):
        parts = _EXPR.split(name)
        if "matrix." in name:
            suffix = ""
        return re.compile("^" + ".+".join(re.escape(p) for p in parts) + suffix + "$")
    return re.compile("^" + re.escape(job_id) + r"( \(.*\))?$")


def _prefix(job_id: str, job: dict[str, Any]) -> str:
    name = job.get("name")
    return _EXPR.split(name)[0] if isinstance(name, str) else job_id


def _local(job: dict[str, Any]) -> str | None:
    """The file of a workflow in this repository that ``job`` calls, or None."""
    uses = str(job.get("uses", ""))
    return uses.removeprefix("./.github/workflows/") if uses.startswith("./.github/workflows/") else None


def _workflow_jobs(config: dict[str, Any], file: str, workflows: Path, seen: tuple[str, ...] = ()) -> list[Job]:
    """The jobs of ``file`` bar its skipped_in_release ones, a call of a workflow here replaced by that workflow's
    jobs: one passing child must not stand for siblings that skipped."""
    jobs = []
    for job_id, job in load(workflows / file).get("jobs", {}).items():
        if job_id in (config.get("skipped_in_release") or {}).get(file, {}):
            continue
        callee = _local(job)
        if callee and callee not in seen and (workflows / callee).is_file():
            jobs += _workflow_jobs(config, callee, workflows, (*seen, file))
        else:
            jobs.append(Job(file, job_id, name_pattern(job_id, job), "uses" in job, _prefix(job_id, job)))
    return jobs


def gate_jobs(config: dict[str, Any], workflows: Path = WORKFLOWS) -> list[Job]:
    jobs = []
    for file, role in config["workflows"].items():
        if role == "gate":
            jobs += _workflow_jobs(config, file, workflows)
    return jobs


def static_legs(job_id: str, job: dict[str, Any]) -> list[str] | None:
    """The name of each leg of a matrix written out in the file, as GitHub names it in a release run (a literal
    ``exclude`` applied, one keyed on the event evaluating to nothing), or None when the matrix or the name is computed."""
    matrix = (job.get("strategy") or {}).get("matrix")
    if not isinstance(matrix, dict):
        return None
    axes = {k: v for k, v in matrix.items() if k not in ("include", "exclude")}
    if any(not isinstance(v, list) or any(isinstance(x, str) and "${{" in x for x in v) for v in axes.values()):
        return None
    name = job.get("name", job_id)
    if not isinstance(name, str) or (_EXPR.search(name) and "matrix." not in name):
        return None
    names = [_leg_name(name, leg) for leg in _matrix_legs(matrix, axes)]
    return None if None in names else [n for n in names if n is not None]


def _matrix_legs(matrix: dict[str, Any], axes: dict[str, list[Any]]) -> list[dict[str, Any]]:
    """The product of the axes, with each ``include`` entry joined to the legs it agrees with, else a leg of its own."""
    legs: list[dict[str, Any]] = [{}]
    for key, values in axes.items():
        legs = [{**leg, key: value} for leg in legs for value in values]
    legs = _without_excluded(legs, matrix.get("exclude") or []) if axes else []
    for extra in matrix.get("include") or []:
        matched = [leg for leg in legs if all(leg.get(k) == v for k, v in extra.items() if k in axes)] if axes else []
        for leg in matched:
            leg.update(extra)
        if not matched:
            legs.append(dict(extra))
    return legs


def _without_excluded(legs: list[dict[str, Any]], excludes: list[Any]) -> list[dict[str, Any]]:
    """The legs no literal ``exclude`` entry matches. An entry holding an expression is keyed on the event, and
    evaluates to a value no axis has in a release run, so it removes nothing."""
    literal = [e for e in excludes if isinstance(e, dict) and not any("${{" in str(v) for v in e.values())]
    return [leg for leg in legs if not any(all(leg.get(k) == v for k, v in e.items()) for e in literal)]


def _leg_name(name: str, leg: dict[str, Any]) -> str | None:
    """A leg's name as GitHub writes it, or None when an expression in the name is left unresolved."""
    if "matrix." not in name:
        return f"{name} ({', '.join(str(value) for value in leg.values())})"
    text = _EXPR.sub(lambda m: str(leg.get(m.group(0)[3:-2].strip().removeprefix("matrix."), "")), name)
    return None if _EXPR.search(text) else text


def _check_files(listed: dict[str, Any], files: set[str]) -> list[str]:
    problems = [f"{file} is not in .github/release-gate.yml: add it as `gate`, or with the reason the release "
                "does not need it" for file in sorted(files - set(listed))]
    problems += [f".github/release-gate.yml lists {file}, which does not exist" for file in sorted(set(listed) - files)]
    problems += [f"{file}: give `gate` or the reason it is left out" for file, role in listed.items()
                 if not isinstance(role, str) or not role.strip()]
    return problems


def _calls(workflows: Path) -> dict[str, dict[str, Any]]:
    """The workflows gate.yml calls, by file name, with their call job."""
    gate = load(workflows / GATE) if (workflows / GATE).is_file() else {"jobs": {}}
    return {str(job["uses"]).removeprefix("./.github/workflows/"): job for job in gate.get("jobs", {}).values()
            if str(job.get("uses", "")).startswith("./.github/workflows/")}


def _check_calls(listed: dict[str, Any], files: set[str], workflows: Path) -> list[str]:
    problems = []
    called = _calls(workflows)
    gates = {file for file, role in listed.items() if role == "gate"}
    for file in sorted(gates & files):
        call = called.get(file)
        if call is None:
            problems.append(f"{file} is `gate` but gate.yml does not call it")
        elif (call.get("with") or {}).get("release") is not True:
            problems.append(f"gate.yml calls {file} without `release: true`")
        inputs = (triggers(load(workflows / file)).get("workflow_call") or {}).get("inputs") or {}
        if (inputs.get("release") or {}).get("type") != "boolean":
            problems.append(f"{file} has no boolean `release` input under on.workflow_call")
    problems += [f"gate.yml calls {file}, which .github/release-gate.yml does not list as `gate`"
                 for file in sorted(set(called) - gates)]
    return problems


def _check_skips(config: dict[str, Any], workflows: Path) -> list[str]:
    problems = []
    for file, skipped in (config.get("skipped_in_release") or {}).items():
        jobs = load(workflows / file).get("jobs", {}) if (workflows / file).is_file() else {}
        problems += [f"skipped_in_release names {file} job {job_id}, which does not exist"
                     for job_id in skipped if job_id not in jobs]
        problems += [f"skipped_in_release {file} {job_id}: give the reason" for job_id, reason in skipped.items()
                     if not isinstance(reason, str) or not reason.strip()]
    return problems


def computed_legs(config: dict[str, Any], workflows: Path = WORKFLOWS) -> list[str]:
    """The legs of each matrix the workflow computes at run time, as ``computed_legs`` names them: the job's name
    and, in brackets, the name of the directory of each file its glob finds (from the repository root)."""
    root = workflows.parents[1]
    return [f"{name} ({path.parent.name})" for name, pattern in (config.get("computed_legs") or {}).items()
            for path in sorted(root.glob(str(pattern)))]


def _check_computed(config: dict[str, Any], jobs: list[Job], workflows: Path) -> list[str]:
    problems = []
    for name, pattern in (config.get("computed_legs") or {}).items():
        if not any(job.matches(name) for job in jobs):
            problems.append(f"computed_legs names {name!r}, which matches no job of a gate workflow")
        if not list(workflows.parents[1].glob(str(pattern))):
            problems.append(f"computed_legs {name!r}: {pattern} finds no file, so no leg would be required")
    return problems


def check(config: dict[str, Any], workflows: Path = WORKFLOWS) -> list[str]:
    """Every way the gate list and the workflow files disagree."""
    listed = config.get("workflows") or {}
    files = {p.name for p in workflows.glob("*.yml")} | {p.name for p in workflows.glob("*.yaml")}
    problems = _check_files(listed, files) + _check_calls(listed, files, workflows) + _check_skips(config, workflows)
    if problems:
        return problems
    jobs = gate_jobs(config, workflows)
    required = config.get("required") or []
    problems = [f"required job {name!r} matches no job of a gate workflow" for name in required
                if not any(job.matches(name) for job in jobs)]
    problems += _check_computed(config, jobs, workflows)
    for job in jobs:   # one passing leg must not stand for a leg that never ran
        legs = static_legs(job.id, load(workflows / job.workflow)["jobs"][job.id]) or []
        problems += [f"{job.workflow} {job.id}: matrix leg {leg!r} is not in `required`" for leg in legs
                     if leg not in required]
    return problems


def _segments(name: str) -> list[str]:
    return [part.strip() for part in name.split(" / ")]


def _gate_job_problems(gate_job: Job, ours: list[dict[str, Any]]) -> list[str]:
    """Why one job of a gate workflow did not pass in this run, or an empty list."""
    if gate_job.calls:   # a reusable call: its own jobs carry its id as a name segment
        mine = [j for j in ours if gate_job.id in _segments(j["name"])[:-1]]
        return [] if any(j.get("conclusion") in _PASSED for j in mine) else [
            f"{gate_job.workflow} {gate_job.id}: no job of it passed"]
    mine = [j for j in ours if gate_job.matches(_segments(j["name"])[-1])]
    if not mine:
        return [f"{gate_job.workflow} {gate_job.id}: did not run"]
    return [f"{j['name']}: {j.get('conclusion') or 'did not finish'}, not success"
            for j in mine if j.get("conclusion") in ("skipped", None)]  # a failure is named once, by verdict()


def verdict(config: dict[str, Any], run_jobs: list[dict[str, Any]], workflows: Path = WORKFLOWS) -> list[str]:
    """Why this gate run does not pass, or an empty list."""
    gate = load(workflows / GATE).get("jobs", {})
    parts = {job_id for job_id in gate} | {str(job["name"]) for job in gate.values() if job.get("name")}
    run_jobs = latest_attempt(run_jobs)
    # The gate's own jobs only: release.yml's readiness and build jobs share the run but are not the gate.
    ours = [j for j in run_jobs if set(_segments(j["name"])) & parts and _segments(j["name"])[-1] != VERDICT_JOB]
    problems = [f"{j['name']}: {j.get('conclusion')}" for j in ours
                if j.get("conclusion") not in (*_PASSED, "skipped", None)]
    for gate_job in gate_jobs(config, workflows):
        problems += _gate_job_problems(gate_job, ours)
    # A required job that ran is judged above; one that never ran is named here, once.
    ran = {_segments(j["name"])[-1] for j in ours if j.get("conclusion") not in ("skipped", None)}
    required = [*(config.get("required") or []), *computed_legs(config, workflows)]
    problems += [f"required job {name!r} did not run" for name in required if name not in ran]
    return sorted(set(problems))


def latest_attempt(run_jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each job as its newest attempt left it: "Re-run failed jobs" makes a new attempt of the failed jobs alone,
    so the jobs of every attempt are read and a failure a later attempt repaired is dropped."""
    newest: dict[str, int] = {}
    for job in run_jobs:   # by name and attempt: names GitHub cut at 100 characters can repeat within one attempt
        newest[job["name"]] = max(newest.get(job["name"], 0), int(job.get("run_attempt") or 1))
    return [job for job in run_jobs if int(job.get("run_attempt") or 1) == newest[job["name"]]]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="the gate list against the workflow files")
    run = sub.add_parser("verdict", help="pass or fail one gate run from its jobs")
    run.add_argument("--jobs", type=Path, required=True, help="the run's jobs, as the GitHub API lists them")
    args = parser.parse_args(argv)
    config = load(CONFIG)
    if args.command == "check":
        found = check(config)
    else:
        data = json.loads(args.jobs.read_text(encoding="utf-8"))
        found = verdict(config, data["jobs"] if isinstance(data, dict) else data)
    for problem in found:
        print(f"::error::{problem}", file=sys.stderr)
    if not found:
        print("release gate: ok" if args.command == "verdict" else "release gate list: ok")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
