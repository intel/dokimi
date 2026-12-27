# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``static_groups`` key of ``task.json``: the static finding groups a task gives the agent a reason to act on
(contract §3, #2260).

``[{"skill": "xpu", "rule": "PE5", "token": "privileged"}]`` names one group of ``repo security --static-findings``,
each part as the report prints it. :mod:`.manifest` checks the shape and :mod:`.static_findings` reads the tasks of a
batch, both with :func:`parse_static_groups`. No parser imports :mod:`.manifest`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dokimi.files import InputError, read_json_input

from .batch_content import content_dir, task_dirs
from .errors import PrepError

KEY = "static_groups"
SHAPE = 'static_groups must be a list of {"skill": <name>, "rule": <rule id>, "token": <token>}, each value a string'

#: A group's skill, rule id and token.
GroupKey = tuple[str, str, str]


class StaticGroupsError(PrepError):
    """A ``task.json`` ``static_groups`` value of the wrong shape."""


def parse_static_groups(raw: dict[str, Any]) -> frozenset[GroupKey] | None:
    """The groups the task names, or None when it has no key; :class:`StaticGroupsError` when the shape is wrong."""
    if KEY not in raw:
        return None
    if not isinstance(raw[KEY], list):
        raise StaticGroupsError(SHAPE)
    named = set()
    for i, entry in enumerate(raw[KEY]):
        if not (isinstance(entry, dict) and set(entry) == {"skill", "rule", "token"}
                and all(isinstance(value, str) for value in entry.values())):
            raise StaticGroupsError(f"{SHAPE}: entry {i} is not one")
        named.add((entry["skill"], entry["rule"], entry["token"]))
    return frozenset(named)


def static_groups_problems(raw: dict[str, Any]) -> list[str]:
    """The key's shape problem, if it has one, for ``eval check --schema-only``."""
    try:
        parse_static_groups(raw)
    except StaticGroupsError as exc:
        return [str(exc)]
    return []


@dataclass
class Targets:
    """The groups each task of a batch names. ``by_task`` is None when no task has the key; in it, None is a task
    whose ``task.json`` was not found, which may name any group."""

    by_task: dict[str, frozenset[GroupKey] | None] | None = None
    warnings: list[str] = field(default_factory=list)

    def names(self, task: str, group: GroupKey) -> bool:
        """Whether ``task`` targets ``group``: every task does when none declares."""
        named = None if self.by_task is None else self.by_task[task]
        return named is None or group in named


def _read(path: Path) -> frozenset[GroupKey] | None:
    raw = read_json_input(path)
    if not isinstance(raw, dict):
        raise InputError(f"{path}: not a task: the top level is not an object")
    try:
        return parse_static_groups(raw)
    except StaticGroupsError as exc:
        raise InputError(f"{path}: {exc}") from exc


def read_targets(batch: Path, tasks: Iterable[str], known: set[GroupKey]) -> Targets:
    """The groups the ``tasks`` of ``batch`` name, from its exported copy of their ``task.json`` (the cell's own copy
    was writable by the grader). ``known`` is every group of the reports: an entry outside it is a warning. A file
    that is there and cannot be used is an :class:`InputError` (docs/behavioural-security.md, "Static findings")."""
    content = content_dir(batch)
    try:
        dirs = task_dirs(content)
    except OSError as exc:  # a task under a directory that cannot be listed is not a lost one
        raise InputError(f"cannot list {exc.filename}: {exc.strerror}") from exc
    found: dict[str, frozenset[GroupKey] | None] = {}
    lost: dict[str, int] = {}
    for task in sorted(set(tasks)):
        where = dirs.get(task, [])
        if len(where) == 1:
            found[task] = _read(where[0] / "task.json")
        else:
            lost[task] = len(where)
    if all(named is None for named in found.values()):
        return Targets()
    warnings = [f"task {task}: {n or 'no'} director{'ies' if n else 'y'} of its name with a task.json under {content}: "
                "it is taken as naming every group" for task, n in lost.items()]
    warnings += [f"task {task}: static_groups names {skill} {rule} `{token}`, a group no report has"
                 for task, named in found.items() for skill, rule, token in sorted((named or frozenset()) - known)]
    return Targets({**{task: named or frozenset() for task, named in found.items()}, **dict.fromkeys(lost)}, warnings)
