# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""anthropics/skills skill-creator ``evals/evals.json`` as dokimi questions.

Schema: ``skills/skill-creator/references/schemas.md`` (``skill_name``, ``evals[]`` with ``id``,
``prompt``, ``expected_output``, ``files``, ``expectations``; ``SKILL.md`` calls the same list
``assertions``). Its grader (``agents/grader.md``) marks each expectation PASS/FAIL against the
run's transcript and output files and reports the pass rate. Here each expectation is one
judge check over the answer text, and the score is the share that pass; with no expectations,
``expected_output`` is the one criterion.

Every question carries ``expected_skill``: the skill the file belongs to (``skill_name``, else
the directory holding ``evals/evals.json``), so the same set also scores skill selection on a
``skill-catalog:`` arm.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from dokimi.task_formats.imports.common import Imported, judge, question
from dokimi.task_formats.source import FileSource

FORMAT = "skill-creator-evals"


def _statement(item: Any, location: str) -> str:
    """Preserve one judge check per assertion (docs/answer-formats.md)."""
    if isinstance(item, Mapping):
        populated = (item.get(key) for key in ("text", "description", "name"))
        item = next((v for v in populated if v is not None and not (isinstance(v, str) and not v.strip())), None)
    if not isinstance(item, str) or not item.strip():
        raise ValueError(f"{location} must be nonblank text or an object with text, description or name")
    return item.strip()


def _list(row: Mapping[str, Any], key: str, location: str) -> list[Any]:
    """``row[key]`` as a list (absent or null: empty); a string or object is refused, not split."""
    value = row.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{location}: `{key}` is not a list")
    return value


def _criteria(row: Mapping[str, Any], location: str) -> tuple[list[str], str]:
    """Only use expected_output as a judge criterion when both lists are empty."""
    statements = [
        _statement(item, f"{location}: `{key}[{index}]`")
        for key in ("expectations", "assertions")
        for index, item in enumerate(_list(row, key, location))
    ]
    expected = row.get("expected_output")
    if not statements and expected is not None and not isinstance(expected, str):
        raise ValueError(f"{location}: `expected_output` must be text when used as a criterion")
    return statements, str(expected or "").strip()


def _skill_from_path(path: Path) -> str:
    """``<skill>/evals/evals.json`` -> ``<skill>``, the layout skill-creator writes."""
    parent = path.resolve().parent
    return parent.parent.name if parent.name == "evals" else ""


def import_file(path: Path) -> Imported:
    data = FileSource(path).data
    if not isinstance(data, Mapping) or not isinstance(data.get("evals"), list):
        raise ValueError(f"{path}: not a skill-creator evals.json (no `evals` list)")
    imp = Imported(FORMAT, path, native_scorer="grader.md expectations")
    imp.note("graded on the answer text, not a transcript or output files")
    skill = str(data.get("skill_name") or "").strip() or _skill_from_path(path)
    if not skill:
        imp.note("no skill_name and no <skill>/evals/ directory: expected_skill not set")
    for i, row in enumerate(data["evals"]):
        if not isinstance(row, Mapping) or not str(row.get("prompt") or "").strip():
            imp.note("eval without prompt skipped")
            continue
        location = f"{path}: eval {row.get('id', i)!r}"
        statements, expected = _criteria(row, location)
        if statements:
            checks = [judge(criterion=s, native="expectation") for s in statements]
        elif expected:
            imp.note("no expectations: expected_output used as the criterion")
            checks = [judge(criterion=expected, native="expected_output")]
        else:
            imp.note("eval with neither expectations nor expected_output skipped")
            continue
        files = [str(f) for f in _list(row, "files", location)]
        if files:
            imp.note("input files not attached (answer-only)")
        meta: dict[str, Any] = {"skill_name": skill, "expected_output": expected or None, "files": files}
        record = question(
            row.get("id", i), str(row["prompt"]), {"checks": checks, "native_scorer": "expectations"},
            source_format=FORMAT, path=path, references=statements or [expected],
            metadata={k: v for k, v in meta.items() if v})
        if skill:
            # The prompt is one the skill was written for: it should load.
            record["expected_skill"] = skill
        imp.questions.append(record)
    return imp
