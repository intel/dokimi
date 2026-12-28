# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Reading and writing what an eval report is built from: the eval file, its sibling answers file
and the Q&A sidecar. Shared by the paired report (:mod:`dokimi.report.eval_report`) and the
one-condition page (:mod:`dokimi.report.single_condition_report`)."""

from __future__ import annotations

import json
import re
from typing import Any

from dokimi.artifacts import save_artifact
from dokimi.question_ids import refuse_repeats, repeats
from dokimi.records import EXPECTED_OUTCOMES, Record, RecordError, record, records


def difficulty(e: Record, default):
    # Absent and null differ here, as they always have: a record without the key
    # prints ``default``, one with ``difficulty: null`` prints None.
    return e.raw.get("difficulty", default)


def answers_by_id(answers_path: str) -> dict[str, Record]:
    """The answers file next to an eval file, by question key, for the Q&A sidecar.

    A missing answers file means no answers in the sidecar. A record that cannot be
    read drops only itself, with a warning naming it.
    """
    from pathlib import Path

    try:
        data = json.loads(Path(answers_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
        return {}
    items = data.get("answers") if isinstance(data, dict) else data
    return answers_from_items(items, source=answers_path)


def answers_from_items(items: Any, *, source: str) -> dict[str, Record]:
    """Answers given in a list (an answers file's, or an arms artifact's own), by question key.

    An id two records hold has no answer, with a warning naming the rows: neither is known to be the eval row's.
    """
    import sys

    if not isinstance(items, list):
        return {}
    read: list[tuple[int, Record]] = []
    for i, item in enumerate(items):
        try:
            read.append((i, record(item, source=f"{source} answers", index=i, kind="answers")))
        except RecordError as exc:
            print(f"⚠ {exc}; its answers are left out of the Q&A sidecar", file=sys.stderr)
    out = {rec.key: rec for _, rec in read}
    for repeat in repeats((i, rec.question_id, ("",)) for i, rec in read):
        print(f"⚠ {source} answers: {repeat}; no answer for it in the Q&A sidecar", file=sys.stderr)
        del out[repeat.qid]
    return out


def eval_records(data: dict, eval_path: str) -> list[Record]:
    """The evaluations of *data*, refused when two answer rows, or two ask rows, share an id: each row is counted,
    and one id's answers go to both in the Q&A sidecar (docs/benchmarking-and-comparison.md)."""
    all_evals = records(data["evaluations"], source=eval_path, kind="evaluations")
    for outcome in EXPECTED_OUTCOMES:
        refuse_repeats(((i, e.question_id, ("",)) for i, e in enumerate(all_evals) if e.expected_outcome == outcome),
                       where=f"--eval {eval_path} evaluations")
    return all_evals


def load_eval(eval_path: str) -> dict:
    """The eval file's JSON object, or a RecordError naming the file."""
    try:
        with open(eval_path, encoding="utf-8") as f:
            data = json.load(f)
    except OSError as exc:
        raise RecordError(f"cannot read {eval_path}: {exc}") from exc
    except RecursionError as exc:  # nested too deeply to parse
        raise RecordError(f"{eval_path} is nested too deeply to read as JSON") from exc
    except ValueError as exc:  # not JSON, or not UTF-8
        raise RecordError(f"{eval_path} is not valid UTF-8 JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("evaluations"), list):
        raise RecordError(f"{eval_path} is not a JSON object with an `evaluations` list")
    return data


def sidecar_question_text(e: Record) -> str | None:
    """The record's question text, else its raw ``question_text`` when that is a string (a blank
    one stays ``""``); ``None`` when there is none or it is not text."""
    raw = e.raw.get("question_text")
    return e.question_text or (raw if isinstance(raw, str) else None)


def write_qa_json(path: str, payload: dict) -> None:
    """Save the Q&A sidecar as a ``report_qa`` artifact, or raise a RecordError naming ``path``.

    A payload the schema refuses raises ``ArtifactValidationError``, the payload kept at ``<path>.rejected``.
    """
    try:
        save_artifact("report_qa", payload, path, ensure_ascii=False)  # people read it
    except OSError as exc:
        raise RecordError(f"cannot write {path}: {exc.strerror or exc}") from exc


def answers_for_sidecar(eval_path: str, answers_path: str | None) -> dict[str, Record]:
    """The sidecar's answers: ``answers_path``'s, none when it is ``""`` (a run whose answers cannot
    be taken: the answers file next to its eval is not the run's), else the file next to ``eval_path``."""
    if answers_path == "":
        return {}
    return answers_by_id(answers_path or sibling_answers_path(eval_path))


def sibling_answers_path(eval_path: str) -> str:
    """The answers file an eval file was judged from: its parent directory ``eval`` becomes ``answers``,
    for a relative, absolute or native path (``eval/demo.json`` as well as ``/x/eval/demo.json``)."""
    return re.sub(r"(^|[\\/])eval(?=[\\/][^\\/]*$)", r"\1answers", eval_path, count=1)
