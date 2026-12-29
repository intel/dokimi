# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Blind independent review of saved probe answers against their source spans."""

from __future__ import annotations

import csv
import hashlib
import json
import random
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from dokimi.digest import json_hex

from .measure import ERRORED, LENIENT_CORRECT, STRICT_CORRECT, VERDICTS
from .probes import anchors

_WORKSHEET_FIELDS = ("source", "question", "expected", "response")


@dataclass(frozen=True)
class ReviewItem:
    """Keep model, arm and original verdict out of the worksheet."""

    identity: str
    source: str
    question: str
    expected: str
    response: str
    verdict: str

    @property
    def item_id(self) -> str:
        raw = json.dumps([self.identity, self.source, self.question, self.expected, self.response])
        return hashlib.sha256(raw.encode("utf-8", errors="surrogatepass")).hexdigest()[:20]


def _records(document: dict, key: str, *text_fields: str) -> list[dict]:
    value = document.get(key)
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise ValueError(f"{key} must be a list of objects")
    for field in text_fields:
        if any(not isinstance(row.get(field), str) for row in value):
            raise ValueError(f"{key}.{field} must be a string")
    if "id" in text_fields:
        counts = Counter(row["id"] for row in value)
        for identifier, count in counts.items():
            if count > 1:
                raise ValueError(f"{key} has duplicate id {identifier!r}")
    return value


def _source_text(atom: dict, spans: dict[str, str]) -> str:
    ids = atom.get("span_ids")
    if not isinstance(ids, list) or any(not isinstance(key, str) for key in ids):
        raise ValueError("atoms.span_ids must be a list of strings")
    return "\n".join(spans[key] for key in ids)


def _check_answer_key(atoms: dict, probes: dict) -> None:
    bundle = atoms.get("bundle", {})
    if not isinstance(bundle, dict):
        raise ValueError("bundle must be an object")
    digest = bundle.get("measured_digest")
    if digest and probes.get("atoms_ref_digest") and digest != probes["atoms_ref_digest"]:
        raise ValueError("probe and atom answer keys have different digests")
    if not isinstance(probes.get("model"), str):
        raise ValueError("model must be a string")


def review_items(atoms: dict, probes: dict) -> list[ReviewItem]:
    """Join saved probe runs to the answer key used for extraction."""
    _check_answer_key(atoms, probes)
    spans = {s["id"]: s["text"] for s in _records(atoms, "spans", "id", "text")}
    atom_rows = _records(atoms, "atoms", "id", "answer")
    if "answer_key_sha256" in probes and probes["answer_key_sha256"] != json_hex(atom_rows):
        raise ValueError("probe was graded with a different answer key")
    keys = {a["id"]: a for a in atom_rows}
    runs = _records(probes, "runs", "atom_id", "probe_kind", "arm", "question", "response", "verdict")
    items = []
    for row in runs:
        if row["verdict"] == ERRORED or not row["response"].strip():
            continue
        atom = keys[row["atom_id"]]
        source = _source_text(atom, spans)
        if not source.strip() or row["verdict"] not in VERDICTS:
            raise ValueError("review requires source spans and recognized verdicts")
        expected = atom["answer"]
        if row["probe_kind"] == "reversal":
            statement = atom.get("statement")
            if not isinstance(statement, str):
                raise ValueError("atoms.statement must be a string for reversal probes")
            expected = f"Refuse the premise. The truth is: {statement}"
        identity = json.dumps([probes["model"], row["arm"], row["atom_id"], row["probe_kind"]])
        items.append(ReviewItem(identity, source, row["question"], expected,
                                row["response"], row["verdict"]))
    return items


def _cell(text: str) -> str:
    # Source text and responses can start with spreadsheet formulas.
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def worksheet(items: list[ReviewItem], path: Path, seed: int) -> None:
    """Write a randomly ordered copy without leaking a system label or the assignment."""
    if not items or len({i.item_id for i in items}) != len(items):
        raise ValueError("expected unique, nonempty review items")
    shuffled = items.copy()
    random.Random(seed).shuffle(shuffled)
    limit = csv.field_size_limit()
    rows = []
    for item in shuffled:
        fields = [_cell(getattr(item, name)) for name in _WORKSHEET_FIELDS]
        for name, field in zip(_WORKSHEET_FIELDS, fields, strict=True):
            if len(field) > limit:
                raise ValueError(f"review item {item.item_id}: {name} exceeds the CSV field limit of {limit} "
                                 "characters; use a probe run with shorter fields")
        rows.append([item.item_id, *fields, "", ""])
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", errors="replace", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(["id", *_WORKSHEET_FIELDS, "supported", "grade"])
        writer.writerows(rows)


def read_labels(items: list[ReviewItem], path: Path) -> dict[str, tuple[str, str]]:
    """Require a complete review and reject duplicate or foreign IDs."""
    expected = {i.item_id: i for i in items}
    labels = {}
    with path.open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            key, support, grade = row["id"], row["supported"], row["grade"]
            if key in labels or support not in ("yes", "no", "unclear") or grade not in VERDICTS:
                raise ValueError(f"duplicate or invalid label for {key}")
            item = expected.get(key)
            if item is None or any(row[name] != _cell(getattr(item, name)) for name in _WORKSHEET_FIELDS):
                raise ValueError(f"changed or foreign worksheet row {key}")
            labels[key] = (support, grade)
    if labels.keys() != expected.keys():
        raise ValueError("review IDs do not match the input answers")
    return labels


def calibration(items: list[ReviewItem], reviews: list[Path]) -> dict:
    """Report disagreement and error counts on supported keys with consensus grades."""
    if len({p.resolve() for p in reviews}) != len(reviews) or len(reviews) < 2:
        raise ValueError("supply at least two distinct reviewer files")
    raters = [read_labels(items, path) for path in reviews]
    status: Counter[str] = Counter()
    pairs = []
    support_agreement = grade_agreement = 0
    for item in items:
        labels = {r[item.item_id] for r in raters}
        support_agreement += len({support for support, _ in labels}) == 1
        grade_agreement += len({grade for _, grade in labels}) == 1
        if len(labels) != 1:
            status["disagreement"] += 1
            continue
        support, grade = labels.pop()
        status[support] += 1
        if support == "yes":
            pairs.append((grade, item.verdict))
    result: dict = {"n": len(items), "reviewers": len(raters), "support": dict(status),
                    "support_unanimous": support_agreement, "grade_unanimous": grade_agreement,
                    "n_supported_consensus": len(pairs)}
    for name, good in (("strict", STRICT_CORRECT), ("lenient", LENIENT_CORRECT)):
        positive = sum(h in good for h, _ in pairs)
        negative = len(pairs) - positive
        fail = sum(h in good and j not in good for h, j in pairs)
        passed = sum(h not in good and j in good for h, j in pairs)
        result[name] = {"human_positive": positive, "human_negative": negative,
                        "false_fail": fail, "false_pass": passed,
                        "false_fail_rate": fail / positive if positive else None,
                        "false_pass_rate": passed / negative if negative else None}
    return result


def anchor_flags(items: list[ReviewItem]) -> dict[str, list[str]]:
    """Unmatched values and flags warrant review even when the key paraphrases the span."""
    return {i.item_id: sorted(missing) for i in items
            if (missing := anchors(i.expected) - anchors(i.source))}
