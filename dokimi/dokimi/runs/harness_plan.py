# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``plan.v1`` of a ``tasks run``, ``agent run`` or ``explore run`` and the ``result.v1`` status of each
of its cells (#94 R2, R-14).

A ``tasks run`` cell is one harness on one task and rep (arm ``<harness>``), passed or failed by the task's
verifier. An ``agent run`` cell is one session: an agent under one arm on one task and rep (arm
``<agent>/<arm>``, ``base`` or a helper's name), passed, failed or inconclusive by its checker. An
``explore run`` cell is one arm on one task; it has scores and no verdict, so a cell that ran is
``inconclusive``. Layout: ``docs/run-directories.md``.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dokimi.runs.arms_plan import arms_cell

if TYPE_CHECKING:
    from dokimi.runs.rundir import RunDir

#: An explore arm has scores and no verdict: the run compares the arms.
EXPLORE_NO_VERDICT = "an explore arm has scores and no verdict; the run compares the arms"
_AGENT_STATUSES = {"PASS": "pass", "FAIL": "fail", "INCONCLUSIVE": "inconclusive"}


def _content_digest(items: Iterable[tuple[str, str]]) -> str:
    """Of each ``(name, path)``: the name and the content of the file or directory at the path."""
    from dokimi.subjects.scorecard import _field

    h = hashlib.sha256()
    for name, path in items:
        h.update(_field(name))
        h.update(_ref_digest(path))
    return "sha256:" + h.hexdigest()


def _ref_digest(ref: str) -> bytes:
    """The content of the file or directory at ``ref`` and of each directory link below it, its path, its target
    and the target's content: the walk of ``_digest_ref`` does not follow such a link, while a harness copies the
    tree it points to, so retargeting it is another content."""
    from dokimi.subjects.scorecard import _digest_ref, _field, _raise

    h = hashlib.sha256(_field(str(_digest_ref(ref, base=Path.cwd()))))
    root = Path.cwd() / ref
    walk = os.walk(root, onerror=_raise) if root.is_dir() else ()  # a file or a missing path: no links below it
    links = [Path(top, name) for top, dirs, _ in walk for name in dirs if Path(top, name).is_symlink()]
    for link in sorted(links, key=lambda p: p.relative_to(root).parts):
        h.update(_field(link.relative_to(root).as_posix()) + _field(os.readlink(link)))
        h.update(_field(str(_digest_ref(str(link.resolve()), base=Path.cwd()))))
    return h.digest()


def _values_digest(values: Iterable[str]) -> str:
    """Of each value, its text only: a value is a name or a setting, never a path to read."""
    from dokimi.subjects.scorecard import _field

    h = hashlib.sha256()
    for value in values:
        h.update(_field(value))
    return "sha256:" + h.hexdigest()


def _harness_fingerprint(harness: str, settings: tuple[str, ...], command_template: str | None) -> str:
    """Of ``harness``: its text and ``settings``, and the content of the skill or skills directory it names
    (``docker-claude-skill:<skill>``, ``benchflow-skill:<agent>:<dir>``, ...), which it runs with."""
    from dokimi.harnesses.registry import content_refs
    from dokimi.subjects.scorecard import _field

    h = hashlib.sha256()
    for value in (harness, *settings):
        h.update(_field(value))
    for ref in content_refs(harness, command_template):
        h.update(_ref_digest(ref))
    return "sha256:" + h.hexdigest()


def _plan(*, subjects: list[dict[str, Any]], suite: dict[str, Any], cells: list[dict[str, Any]],
          harnesses: list[str], grader: str, varied: str) -> dict[str, Any]:
    return {
        "subjects": subjects,
        "suites": [suite],
        "models": list(dict.fromkeys(c["model"] for c in cells)),
        "harnesses": list(dict.fromkeys(harnesses)),
        "grader": {"id": grader, "digest": None},
        "varied_variable": varied,
        "cells": cells,
        "budget": {"cells": len(cells)},
    }


def task_cell(harness: str, model: str | None, task: str, rep: int) -> dict[str, Any]:
    """The planned cell of ``harness`` on ``task``, repetition ``rep``."""
    return arms_cell(harness, model, task, rep)


def tasks_plan(tasks: dict[str, Path], harnesses: list[str], *, model: str | None, repeats: int,
               command_template: str | None, network: tuple[str, ...], reason: str) -> dict[str, Any]:
    """The plan of a ``tasks run``: every task x harness x rep, in the order the runner runs them. Each harness
    is a subject, pinned by the ``--command-template`` and ``--network`` it runs under and the content of the skill
    it names; the suite is the tasks (``tasks``: each name -> its directory), pinned by their content."""
    cells = [task_cell(h, model, name, rep) for name in tasks for h in harnesses for rep in range(1, repeats + 1)]
    settings = (command_template or "", *network)
    subjects = [{"id": h, "kind": "harness", "sha": None,
                 "fingerprint": _harness_fingerprint(h, settings, command_template)} for h in harnesses]
    suite = {"id": "tasks", "hash": _content_digest((n, str(p)) for n, p in tasks.items()), "reasons": [reason]}
    return _plan(subjects=subjects, suite=suite, cells=cells, harnesses=harnesses, grader="task-verifier",
                 varied="harness")


def task_status(row: dict[str, Any], *, dry_run: bool) -> tuple[str, str | None]:
    """The ``result.v1`` status of a ``task_runs.v1`` row and its detail: ``pass`` or ``fail`` by its verifier,
    ``infra_error`` for a row with no verdict (the harness raised, the solver made no attempt), ``not_run``
    for a dry run's."""
    from dokimi.harnesses.runner import is_errored

    if dry_run:
        return "not_run", "--dry-run: no agent ran"
    if is_errored(row):
        metrics = row.get("metrics", {})
        return "infra_error", str(metrics.get("error") or metrics.get("solver_error"))
    return ("pass" if row.get("passed") else "fail"), None


def record_task(run: RunDir, row: dict[str, Any], *, dry_run: bool) -> None:
    """Give a ``tasks run`` cell the status of its ``task_runs.v1`` row (:func:`task_status`)."""
    status, detail = task_status(row, dry_run=dry_run)
    model = row.get("model")
    run.record_cell(task_cell(row["harness"], model, row["task"], row.get("repeat", 1))["cell_id"], status,
                    model=None if status == "not_run" else model, detail=detail)


def agent_cell(agent: str, arm: str, model: str, task: str, rep: int) -> dict[str, Any]:
    """The planned cell of one ``agent run`` session: ``agent`` under ``arm`` on ``task``, repetition ``rep``."""
    return arms_cell(f"{agent}/{arm}", model, task, rep)


def agent_plan(tasks: dict[str, Path], agents: list[tuple[str, str]], helpers: dict[str, Path] | None, *,
               repeats: int, route: tuple[str, ...]) -> dict[str, Any]:
    """The plan of an ``agent run``: every task x agent x rep x arm, in the order the runner runs them.
    ``agents`` is each ``(agent, model)``, ``helpers`` each helper's name -> its directory (``None``: the base arm
    alone), ``route`` the mode and model route the agents run under. The agents and helpers are subjects, a helper
    pinned by its content; the suite is the tasks, pinned by their content."""
    arms = ["base", *(helpers or {})]
    cells = [agent_cell(agent, arm, model, name, rep) for name in tasks for agent, model in agents
             for rep in range(1, repeats + 1) for arm in arms]
    subjects = [{"id": f"{agent}={model}", "kind": "agent", "sha": None,
                 "fingerprint": _values_digest((agent, model, *route))} for agent, model in agents]
    subjects += [{"id": f"helper:{name}", "kind": "helper", "sha": None,
                  "fingerprint": _content_digest([(name, str(path))])} for name, path in (helpers or {}).items()]
    suite = {"id": "tasks", "hash": _content_digest((n, str(p)) for n, p in tasks.items()), "reasons": ["--tasks"]}
    return _plan(subjects=subjects, suite=suite, cells=cells, harnesses=list(dict.fromkeys(a for a, _ in agents)),
                 grader="agent-run-checker", varied="helper" if helpers else "agent")


def record_session(run: RunDir, row: dict[str, Any]) -> None:
    """Give an ``agent run`` cell the verdict of its session row: ``pass``, ``fail`` or ``inconclusive``
    (the checker could not decide, the session could not run), the reason as its detail."""
    cid = agent_cell(row["agent"], row["arm"], row["model"], row["task"], row["repeat"])["cell_id"]
    run.record_cell(cid, _AGENT_STATUSES[row["verdict"]], model=row["model"], detail=row.get("reason"))


def explore_cell(arm: str, model: str | None, task: str) -> dict[str, Any]:
    """The planned cell of ``arm`` on the exploration task ``task``."""
    return arms_cell(arm, model, task)


def _tree_digest(root: Path, home: Path) -> str:
    """The content of the repository ``root`` an explorer reads, as git stores it (ignored paths left out), the run
    directory ``home`` left out when it is inside; a root that is not there is ``absent``, which hides no edit. A tree
    with a part that cannot be read is an :class:`InputError`: the digest of what can be read would not change with
    the rest."""
    from dokimi.digest import tree_digest
    from dokimi.files import InputError

    if not os.path.lexists(root):
        return "absent"
    try:
        inside = home.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        inside = None
    try:
        return tree_digest(root, exclude=() if inside in (None, ".") else (inside,), git=True)
    except OSError as exc:
        raise InputError(f"cannot read the repository {root} the explore tasks are scored against, so the run's plan "
                         f"cannot pin it: {exc}. Make the whole tree readable") from exc


def explore_plan(tasks: list[tuple[str, Path, Path]], specs: list[str], *, model: str | None,
                 home: Path) -> dict[str, Any]:
    """The plan of an ``explore run`` in the run directory ``home``: every task x arm, in the order the runner runs
    them. ``tasks`` is each task's ``(id, file, repo root)``. Each arm spec is a subject, pinned by its text; the
    suite is the task files, pinned by their content and that of the tree each is scored against."""
    cells = [explore_cell(spec, model, task) for task, _, _ in tasks for spec in specs]
    subjects = [{"id": spec, "kind": "arm", "sha": None, "fingerprint": _values_digest((spec,))} for spec in specs]
    trees = {root: _tree_digest(root, home) for root in dict.fromkeys(root for _, _, root in tasks)}
    suite = {"id": "explore tasks", "reasons": ["--tasks or --all"],
             "hash": _content_digest((f"{task}\0{root}\0{trees[root]}", str(path)) for task, path, root in tasks)}
    return _plan(subjects=subjects, suite=suite, cells=cells, harnesses=["explore"], grader="localization-f1",
                 varied="explorer")


def record_explore(run: RunDir, row: dict[str, Any]) -> None:
    """Give an ``explore run`` cell its status: ``infra_error`` when the explorer failed, else ``inconclusive``
    (scored, no verdict), its file F1 in the detail."""
    cid = explore_cell(row["arm"], row["model"], row["task"])["cell_id"]
    if row["metrics"]["failed"]:
        run.record_cell(cid, "infra_error", model=row["model"],
                        detail=f"the explorer exited {row['metrics']['returncode']}")
        return
    f1 = row["score"].get("file_f1")
    score = f"file_f1 {f1:.3f}" if isinstance(f1, (int, float)) else "file_f1 n/a"
    run.record_cell(cid, "inconclusive", model=row["model"], detail=f"{score}; {EXPLORE_NO_VERDICT}")
