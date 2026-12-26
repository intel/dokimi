# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``job`` claim: a GitHub Actions job a guidance line names, by its id or its ``name:``, against the workflows GitHub runs (#2089, #2091).

On a line that names a workflow, a code span equal to a job name of it is ``ok``, and one next to the word ``job``
(:mod:`.next_to`) with the shape of a job name is ``fail`` when no job has the name. Without that word a span of the line is
as likely a branch, a group or a step name, so a miss there is no claim. On any other line a span is a claim only when it is
the ``name:`` of a job, of more than one word or next to the word ``job``, or a job's id next to that word: a miss may be a
job of another CI system. A span the baseline held (:mod:`.resolved_before`) that is no claim by these rules is ``unresolved``.
A bold name (:mod:`.next_to`) is never a claim."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import yaml

from . import versions, workflows
from .resolved_before import was_resolved

if TYPE_CHECKING:
    from .core import Scan
    from .markdown import Pieces
    from .next_to import Placed

KIND = "job"
_SHAPE = re.compile(r"\w[\w-]*(?: [\w-]+)*")  # `Agent guidance`, `build-wheels`; not `--all`, nor `Python 3.11`, whose dot is no part of it


@dataclass
class Jobs:
    """The jobs of one workflow: the line of each id and of each plain ``name:``, and why its names are not all known."""

    ids: dict[str, int] = field(default_factory=dict)
    names: dict[str, int] = field(default_factory=dict)
    unknown: str = ""

    def place(self, name: str) -> tuple[str, int] | None:
        """What ``name`` is here (``job id`` or ``job name``) and its line."""
        if name in self.ids:
            return "job id", self.ids[name]
        return ("job name", self.names[name]) if name in self.names else None


def check(scan: Scan, file: str, pieces: Pieces, spans: list[Placed]) -> None:
    """A ``job`` claim for each code span of ``file`` that names a job (see the module)."""
    if not spans:
        return
    jobs, named = _all_jobs(scan), versions.named_workflows(scan, pieces)
    for s in spans:
        if s.bold:
            continue  # a label, not a job: neither resolved nor kept from the baseline
        on_line = named[s.line][1] if s.line in named else []
        flows = [f for f in jobs if f in on_line]  # in tree order; one in a subdirectory is no workflow GitHub runs
        near = "job" in s.words
        if not flows and not near and " " not in s.text:
            continue  # one word on a line about no workflow: `pre-commit` is the tool, not a job of that name
        if verdict := _verdict(jobs, flows, s.text, near and _SHAPE.fullmatch(s.text) is not None):
            scan.add(file, s.line, KIND, s.text, *verdict, s.ctx)
        elif was_resolved(scan, file, KIND, s.text):
            scan.add(file, s.line, KIND, s.text, "unresolved", _lacks(flows, s.text), s.ctx)


def _verdict(jobs: dict[str, Jobs], flows: list[str], name: str, called_job: bool) -> tuple[str, str] | None:
    """The verdict of ``name`` against the workflows ``flows`` its line names, or against every one when it names none; None
    for a miss that is no claim, as is each one the line does not call a job of a workflow it names."""
    if found := _find(jobs, flows or jobs, name):
        return "ok", found
    if not flows or not called_job:
        return None
    doubts = [jobs[f].unknown for f in flows if jobs[f].unknown]
    if other := _find(jobs, jobs, name):
        doubts.append(f"another workflow has it: {other}")
    return "unresolved" if doubts else "fail", "; ".join([_lacks(flows, name), *doubts])


def _find(jobs: dict[str, Jobs], flows: Iterable[str], name: str) -> str | None:
    """Where the first of ``flows`` with a job of this name has it, or None."""
    for f in flows:
        if place := jobs[f].place(name):
            return f"{place[0]} in {f}:{place[1]}"
    return None


def _lacks(flows: list[str], name: str) -> str:
    if not flows:
        return f"no workflow has a job named {name}"
    return f"{', '.join(flows)} {'has' if len(flows) == 1 else 'have'} no job named {name}"


def _all_jobs(scan: Scan) -> dict[str, Jobs]:
    """The jobs of each workflow GitHub runs, in tree order, read once per scan."""
    def make() -> dict[str, Jobs]:
        flows = workflows.runnable(scan)
        scan.preload(flows)
        return {f: _read(scan, f) for f in flows}
    return scan.cached("workflow_jobs", make)


def _read(scan: Scan, path: str) -> Jobs:
    """The jobs of ``path`` from its YAML nodes, which builds no value and expands no alias."""
    if why := scan.unread_reason(path):
        return Jobs(unknown=f"{path} was not read ({why})")
    text = scan.text(path)  # outside the try: a failed git read (SourceError is a ValueError) is no YAML error
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except (yaml.YAMLError, ValueError, RecursionError):  # RecursionError: nested too deep
        return Jobs(unknown=f"{path} is not valid YAML")
    out = Jobs()
    for job, value in _entries(_value(root, "jobs")):
        if not isinstance(job, yaml.ScalarNode):
            continue
        out.ids.setdefault(job.value, job.start_mark.line + 1)  # whatever its value: the workflow declares the id
        name = _value(value, "name")
        if not isinstance(name, yaml.ScalarNode) or name.tag == "tag:yaml.org,2002:null":
            continue
        if "${{" in name.value:
            out.unknown = out.unknown or f"{path}:{name.start_mark.line + 1} builds a job name from an expression ({name.value.strip()})"
        else:
            out.names.setdefault(name.value.strip(), name.start_mark.line + 1)
    return out


def _entries(node: yaml.Node | None) -> list[tuple[yaml.Node, yaml.Node]]:
    return node.value if isinstance(node, yaml.MappingNode) else []


def _value(node: yaml.Node | None, key: str) -> yaml.Node | None:
    """The value of ``key`` in a mapping node: the last one, as YAML's own loader reads a key given twice."""
    return next((v for k, v in reversed(_entries(node)) if isinstance(k, yaml.ScalarNode) and k.value == key), None)
