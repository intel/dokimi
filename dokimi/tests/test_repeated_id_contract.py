# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2404, the class: a file that holds a record twice is not read as if it held one, without a word.

For every file parameter the bad-path contract reaches (``tests/cli_faults.py``) whose good value holds a list of
records with a ``question_id`` or ``id``, the first record is repeated with another answer and score, and the
command must exit 2 or name the id on stderr (``docs/benchmarking-and-comparison.md``, "Two rows with one question
id"). :data:`BASELINE` holds the ones that exit 0 without a word; it only shrinks. A command whose good run does
not exit 0 proves nothing either way and is not checked.
"""

from __future__ import annotations

import copy
import json
from functools import cache
from typing import Any

import pytest

from tests import cli_faults as faults
from tests.cli_faults import Case, Param, Result

#: (command, parameter, path of the list): why the repeat is taken without a word today.
BASELINE: dict[tuple[str, str, str], str] = {
    ("content novelty ground", "--atoms", "atoms"): "both atoms of one id are checked",
    ("content novelty view", "--atoms", "atoms"): "atom ids are not checked for repeats",
    ("eval judge agreement", "--answers", "answers"): "answer rows are not read without --judge",
    ("eval judge agreement", "--checklist", "questions"): "the good value's questions hold no arm, so none replaces one",
    ("eval judge wording", "--answers", "answers"): "both answers are degraded, one intact answer is scored",
    ("eval native-import", "log", "samples"): "both samples are counted",
    ("eval score checklist", "--answers", "evaluations"): "evaluations are not read",
    ("eval score reference", "--answers", "answers"): "both answers are graded and counted",
    ("recheck", "--findings", "findings"): "the first finding of an id is rechecked, the later one never",
    ("report generate", "--eval", "evaluations"): "both evaluations are counted",
    ("scan review", "scan", "answers"): "both answers are counted",
}
#: Lists the check reaches: it only grows.
MIN_CHECKED = 30


def _records_lists(doc: Any, path: tuple = ()) -> list[tuple]:
    """The paths to every list of records with a ``question_id`` or ``id`` in *doc*."""
    if isinstance(doc, dict):
        return [found for key, value in doc.items() for found in _records_lists(value, (*path, key))]
    if not isinstance(doc, list) or not doc:
        return []
    here = [path] if isinstance(doc[0], dict) and _id_of(doc[0]) is not None else []
    return here + [found for i, value in enumerate(doc) for found in _records_lists(value, (*path, i))]


def _id_of(record: dict) -> Any:
    return record.get("question_id", record.get("id"))


def _changed(value: Any) -> Any:
    """*value* with every answer and number changed, so that a reader that keeps one of two records differs."""
    if isinstance(value, dict):
        return {key: f"{item} again" if key == "answer" else item if key in ("id", "question_id") else _changed(item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [_changed(item) for item in value]
    return value + 1 if isinstance(value, (int, float)) and not isinstance(value, bool) else value


def _repeated(doc: Any, path: tuple) -> tuple[bytes, str]:
    """*doc* with the first record of the list at *path* repeated at its end, and that record's id."""
    edited = copy.deepcopy(doc)
    rows = edited
    for step in path:
        rows = rows[step]
    rows.append(_changed(rows[0]))
    return json.dumps(edited).encode(), str(_id_of(rows[0]))


def _targets() -> dict[str, tuple[Param, Any, tuple]]:
    """``command | parameter | list path`` -> what to run, for every good value that holds records."""
    found = {}
    for command, params in faults.path_params().items():
        for param in params:
            if param.role != "file-reader":
                continue
            try:
                doc = json.loads(faults.GOOD_CONTENT.get((command, param.name), "{}"))
            except ValueError:  # JSONL, TOML or Markdown: not a list of records this check can repeat
                continue
            for path in _records_lists(doc):
                found[f"{command} | {param.name} | {'.'.join(map(str, path))}"] = (param, doc, path)
    return found


TARGETS = _targets()


@cache
def _outcome(target: str) -> tuple[Result, Result | None, str]:
    """The good run, the run on the repeated file (``None`` when the good run is not exit 0) and the repeated id."""
    param, doc, path = TARGETS[target]
    good = faults.run(param.command, None, param)
    data, record_id = _repeated(doc, path)
    if good.code != 0:
        return good, None, record_id
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(faults._CONTENT, "repeat", (data, False))
        return good, faults.run(param.command, Case(param, "repeat", True)), record_id


def _silent(result: Result, record_id: str) -> bool:
    return result.code != 2 and repr(record_id) not in result.err


@pytest.mark.parametrize("target", sorted(TARGETS))
def test_a_repeated_record_is_refused_or_named(target):
    """docs/benchmarking-and-comparison.md, "Two rows with one question id": exit 2, or the id on stderr."""
    _, result, record_id = _outcome(target)
    if result is None:
        pytest.skip("the good value does not exit 0 here, so a repeat proves nothing")
    key = tuple(target.split(" | "))
    if key in BASELINE:
        assert _silent(result, record_id), f"{target}: the case holds now, delete its BASELINE entry"
        assert result.code == 0, f"{target}: exit {result.code}: {result.err}"
    else:
        assert not _silent(result, record_id), f"{target}: exit {result.code}, {record_id!r} not named: {result.err}"


def test_the_check_keeps_its_reach_and_every_baseline_entry_is_a_target():
    """#2404: the lists checked only grow, and a baseline entry names one of them with a cause."""
    checked = [target for target in TARGETS if _outcome(target)[1] is not None]
    assert len(checked) >= MIN_CHECKED, f"{len(checked)} lists checked: {sorted(checked)}"
    assert all(BASELINE.values())
    assert {" | ".join(key) for key in BASELINE} <= set(checked)


def test_a_list_of_records_is_found_and_its_first_record_repeated_with_other_values():
    """#2404: lists keyed ``question_id`` or ``id`` are found at any depth; the ids stay, answers and numbers change."""
    doc = {"a": [{"id": 1, "answer": "x", "n": [2], "ok": True}], "b": [{"name": "y"}], "c": {"d": [{"question_id": "q"}]}}
    assert _records_lists(doc) == [("a",), ("c", "d")]
    data, record_id = _repeated(doc, ("a",))
    assert record_id == "1"
    assert json.loads(data)["a"][1] == {"id": 1, "answer": "x again", "n": [3], "ok": True}
