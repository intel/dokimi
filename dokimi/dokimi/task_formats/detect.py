# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The probe registry and the scan: which eval-task format is each path?

A directory a directory probe claims (a task) is one item and is not descended
into; any other directory is walked, and each data file in it is offered to the
file probes. When two probes claim a path about equally, the best is reported
and the others are listed as alternatives with their evidence. After the walk,
a file a config in the scan names (an Inspect ``@task`` file's dataset, an OpenAI
evals spec's samples) is read as the format that config says
(:mod:`dokimi.task_formats.links`). A path nothing claims is reported as
``unknown`` with what it holds, never raised.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from dokimi.task_formats import links
from dokimi.task_formats.configs import (
    HarborSuitesProbe, InspectTaskProbe, OpenAIEvalsSpecProbe, PromptfooProbe, PromptfooTestsProbe,
    is_promptfoo_code,
)
from dokimi.task_formats.datasets import (
    ExploreTaskProbe, InspectSamplesProbe, OpenAIEvalsProbe, QuestionsProbe,
    SkillCreatorEvalsProbe, SkillCreatorTriggerProbe, SkillReachProbe, SweBenchProbe,
)
from dokimi.task_formats.dirs import HarborProbe, TaskMdProbe, TerminalBenchV1Probe
from dokimi.task_formats.model import (
    AMBIGUITY_MARGIN, FORMAT_UNKNOWN, KIND_UNKNOWN, MATCH_THRESHOLD, Fingerprint, Probe, Report,
    mark_importable,
)
from dokimi.task_formats.pointers import LfsPointerProbe
from dokimi.task_formats.source import FileSource

DIR_PROBES: tuple[Probe, ...] = (HarborProbe(), TaskMdProbe(), TerminalBenchV1Probe())
FILE_PROBES: tuple[Probe, ...] = (
    LfsPointerProbe(), SweBenchProbe(), InspectSamplesProbe(), OpenAIEvalsProbe(),
    SkillCreatorEvalsProbe(), SkillCreatorTriggerProbe(), SkillReachProbe(), QuestionsProbe(),
    PromptfooProbe(), PromptfooTestsProbe(), OpenAIEvalsSpecProbe(), ExploreTaskProbe(),
    InspectTaskProbe(), HarborSuitesProbe(),
)
PROBES: tuple[Probe, ...] = DIR_PROBES + FILE_PROBES
_BY_NAME = {p.name: p for p in PROBES}

#: Directories a scan never enters.
SKIP_DIRS = frozenset({".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
                       ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache"})
#: Suffixes a scan offers to the file probes.
SCAN_SUFFIXES = frozenset({".json", ".jsonl", ".csv", ".yaml", ".yml", ".py", ".parquet"})
#: A scan stops after this many files and says so.
MAX_SCAN_FILES = 20000


def _claims(probes: Sequence[Probe], subject: Any) -> list[tuple[Fingerprint, Probe]]:
    found = []
    for probe in probes:
        fp = probe.fingerprint(subject)
        if fp is not None and fp.confidence >= MATCH_THRESHOLD:
            found.append((fp, probe))
    return sorted(found, key=lambda c: -c[0].confidence)


def _evidence(fp: Fingerprint) -> list[str]:
    return [e for e in fp.evidence if e]


def detect(path: Path, probes: Sequence[Probe] | None = None) -> Report | None:
    """The report of the best probe claiming *path*, or ``None`` if none does."""
    path = Path(path)
    if probes is None:
        probes = DIR_PROBES if path.is_dir() else FILE_PROBES
    return _best(path if path.is_dir() else FileSource(path), probes)


def _best(subject: Any, probes: Sequence[Probe]) -> Report | None:
    claims = _claims(probes, subject)
    if not claims:
        return None
    (best_fp, best), rest = claims[0], claims[1:]
    report = mark_importable(best.describe(subject))
    report.confidence = best_fp.confidence
    report.evidence = _evidence(best_fp)
    report.alternatives = [
        {"format": p.name, "confidence": round(fp.confidence, 2), "evidence": _evidence(fp)}
        for fp, p in rest if round(best_fp.confidence - fp.confidence, 6) <= AMBIGUITY_MARGIN
    ]
    return report


def inspect_path(path: Path) -> list[Report]:
    """Every item under *path* (a file, a task directory, or a tree), or one ``unknown``."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"no such file or directory: {path}")
    if not path.is_dir():  # a file, or a device or FIFO: read as one file
        return [detect(path) or unknown(path)]
    scan = _Scan()
    scan.walk(path)
    reports = links.resolve(scan.entries, _BY_NAME, scan.unread)
    if not reports:
        reports = [unknown(path)]
    if scan.truncated:
        reports[-1].problems.append(f"scan stopped after {MAX_SCAN_FILES} files")
    return reports


class _Scan:
    """Every task directory and data file under a root, each with its report or ``None``,
    and the ``unknown`` report of each unclaimed file that could not be read or parsed."""

    def __init__(self) -> None:
        self.files = 0
        self.truncated = False
        self.entries: list[links.Entry] = []
        self.unread: dict[Path, Report] = {}

    def walk(self, directory: Path) -> None:
        try:
            task = detect(directory, DIR_PROBES)
        except OSError as exc:  # a task.md (or the directory) the probes could not read
            task = Report(directory, FORMAT_UNKNOWN, KIND_UNKNOWN, problems=[f"cannot read: {exc}"])
        if task is not None:
            self.entries.append((directory, task))
            return
        try:
            children = sorted(directory.iterdir())
        except OSError as exc:  # a directory that cannot be listed: shown, not skipped
            self.entries.append((directory, Report(directory, FORMAT_UNKNOWN, KIND_UNKNOWN, problems=[f"cannot read: {exc}"])))
            return
        for child in children:
            if self.truncated:
                return
            self._child(child)

    def _child(self, child: Path) -> None:
        if child.is_symlink():
            return
        if child.is_dir():
            if child.name not in SKIP_DIRS and not child.name.startswith("."):
                self.walk(child)
            return
        if not child.is_file() or not (child.suffix.lower() in SCAN_SUFFIXES or is_promptfoo_code(child)):
            return  # a FIFO or device would block or never end
        self.files += 1
        if self.files > MAX_SCAN_FILES:
            self.truncated = True
            return
        source = FileSource(child)
        report = _best(source, FILE_PROBES)
        self.entries.append((child, report))
        if report is None and (fallback := unknown(child, source)).problems:
            self.unread[child] = fallback  # source is cached: the file is not read again


# --- unknown -----------------------------------------------------------------

_PROMPT_NAMES = re.compile(r"^(instruction|prompt|task|problem|question)s?[\w-]*\.(md|txt|ya?ml|json)$", re.I)
_VERIFIER_NAMES = re.compile(r"^(test|tests|verify|verifier|run-tests|check|grade|grader)[\w-]*(\.\w+)?$", re.I)
_LISTED = 30


def unknown(path: Path, source: FileSource | None = None) -> Report:
    """Best-effort structure of a path no probe claims (*source*: the file, already read)."""
    report = Report(path, FORMAT_UNKNOWN, KIND_UNKNOWN)
    if path.is_dir():
        names = sorted(p.name + ("/" if p.is_dir() else "") for p in path.iterdir())
        report.details["files"] = names[:_LISTED]
        report.details["prompt_candidates"] = [n for n in names if _PROMPT_NAMES.match(n)]
        report.details["verifier_candidates"] = [n for n in names if _VERIFIER_NAMES.match(n.rstrip("/"))]
        return report
    source = source or FileSource(path)
    data = source.data
    report.problems.extend(source.problems)
    if isinstance(data, dict):
        report.details["keys"] = sorted(map(str, data))[:_LISTED]
    elif source.rows:
        report.items = len(source.rows)
        report.details["row_keys"] = sorted(map(str, source.rows[0]))[:_LISTED]
    return report
