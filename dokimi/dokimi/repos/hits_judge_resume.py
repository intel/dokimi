# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""What ``repo hits judge`` keeps between its runs on one batch (#687), per judge, in ``_eval/hits_judge.json``.

``spent_usd``, ``calls`` and ``unpriced``: what every earlier run of the judge spent, so ``--max-usd`` counts them
(as ``repo run``'s ``--max-batch-usd`` counts ``_eval/spend.json``). ``pending``: the labelled pair records of the
cells whose ``hits_judged.json`` is not written yet (a budget stop, a crash mid-cell). A rerun takes a pair's label
from there or from the cell's ``hits_judged.json`` of the same judge instead of a new call, when the record's
``prompt_sha256`` is the hash of the pair's prompt now: a text that changed since is judged again."""

from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from dokimi.files import InputError

from . import batch_ledger

STATE_FILE = "hits_judge.json"
#: A fully judged cell's file (``repo_hits_judged.v1``), which :mod:`.hits_judge` writes.
HITS_JUDGED = "hits_judged.json"
#: The judge's labels (:mod:`.hits_judge` imports them): a record with another is not reused.
LABELS = ("same point", "related", "unrelated")


def prompt_sha256(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8", errors="surrogatepass")).hexdigest()


def _name(judge: tuple[str, str]) -> str:
    return f"{judge[0]}/{judge[1]}"


@dataclass
class Kept:
    """One judge's entry of the state file: the earlier runs' spend, and the pending records by cell."""

    spent_usd: float = 0.0
    calls: int = 0
    unpriced: int = 0
    pending: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


def _state_path(batch_dir: Path) -> Path:
    return batch_dir / "_eval" / STATE_FILE


def _judges(path: Path) -> dict[str, Any]:
    if not os.path.lexists(path):
        return {}
    judges = json.loads(path.read_text(encoding="utf-8"))["judges"]
    if not isinstance(judges, dict):
        raise ValueError(f"judges is {type(judges).__name__}, not an object")
    return judges


def _count(entry: dict[str, Any], key: str) -> int:
    value = entry[key]
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{key} is {value!r}, not a count")
    return value


def _entry(entry: Any) -> Kept:
    if not isinstance(entry, dict):
        raise ValueError(f"an entry is {type(entry).__name__}, not an object")
    spent = entry["spent_usd"]  # every save writes the three totals: one missing is not a spend of 0
    if isinstance(spent, bool) or not isinstance(spent, (int, float)) or not math.isfinite(spent) or spent < 0:
        raise ValueError(f"spent_usd is {spent!r}, not a usable total")  # NaN would never trip the cap
    pending = entry.get("pending", {})
    if not isinstance(pending, dict) or not all(isinstance(v, list) for v in pending.values()):
        raise ValueError("pending is not an object of lists")
    # a record that cannot be reused (a hand edit: a hash not a string) is dropped, as its pair is asked again
    return Kept(float(spent), _count(entry, "calls"), _count(entry, "unpriced"),
                {str(cell): [r for r in records if _reusable(r)] for cell, records in pending.items()})


def read_kept(batch_dir: Path, judge: tuple[str, str], capped: bool) -> Kept:
    """The judge's entry; a file that cannot be read stops a capped run (the cap cannot be enforced without it),
    as does an entry of the judge that is not a whole one (``null``, a total missing): only no entry is no spend.
    Without a cap nothing is enforced: an unusable file counts as empty, and the run's first save replaces it."""
    path = _state_path(batch_dir)
    try:
        judges = _judges(path)
        return _entry(judges[_name(judge)]) if _name(judge) in judges else Kept()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError) as exc:
        if not capped:
            return Kept()
        raise InputError(f"cannot read the judge spend {path}: {exc}; remove it to start the cap again") from exc


def save_kept(batch_dir: Path, judge: tuple[str, str], kept: Kept) -> None:
    """Write the judge's entry through a new file and a rename; the other judges' entries stay (an unusable file
    is replaced: :func:`read_kept` only lets an uncapped run go on past one)."""
    path = _state_path(batch_dir)
    try:
        judges = _judges(path)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        judges = {}
    judges[_name(judge)] = {"spent_usd": kept.spent_usd, "calls": kept.calls, "unpriced": kept.unpriced,
                            "pending": {cell: records for cell, records in kept.pending.items() if records}}
    batch_ledger.write_json(path, {"judges": judges})


def _cell_file(path: Path) -> tuple[Optional[tuple[str, str]], list[Any]]:
    """The judge that wrote a cell's ``hits_judged.json`` and its pair records; none when it cannot be read."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None, []
    judge = doc.get("judge") if isinstance(doc, dict) else None
    if not isinstance(judge, dict) or not isinstance(judge.get("provider"), str) or not isinstance(
            judge.get("model"), str):
        return None, []
    pairs = doc.get("pairs")
    return (judge["provider"], judge["model"]), pairs if isinstance(pairs, list) else []


def _written(path: Path, judge: tuple[str, str]) -> list[Any]:
    """The pair records of a cell's ``hits_judged.json`` by ``judge``; none when it cannot be read or is another's."""
    writer, pairs = _cell_file(path)
    return pairs if writer == judge else []


def _reusable(record: Any) -> bool:
    return (isinstance(record, dict) and isinstance(record.get("prompt_sha256"), str)
            and record.get("label") in LABELS and isinstance(record.get("reason"), str))


def _held(held: list[dict[str, Any]], records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``held`` and the ``records`` of the prompts it has none for."""
    shas = {r.get("prompt_sha256") for r in held}
    return held + [r for r in records if r.get("prompt_sha256") not in shas]


def earlier_labels(batch_dir: Path, cells: list[str], judge: tuple[str, str],
                   kept: Kept) -> dict[tuple[str, str], dict[str, Any]]:
    """The labelled records the judge left for ``cells``, by ``(cell, prompt_sha256)``: from each cell's
    ``hits_judged.json``, then the pending ones (a later run's). A record with a label outside :data:`LABELS` (a
    hand edit) is left out, so its pair is asked again."""
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for cell in cells:
        for record in [*_written(batch_dir / cell / HITS_JUDGED, judge), *kept.pending.get(cell, [])]:
            if _reusable(record):
                found[(cell, record["prompt_sha256"])] = record
    return found


@dataclass
class Resume:
    """A run's link to the state file: the labels it may reuse, and the save after each paid call."""

    batch_dir: Path
    judge: tuple[str, str]
    kept: Kept
    earlier: dict[tuple[str, str], dict[str, Any]]

    @classmethod
    def load(cls, batch_dir: Path, judge: tuple[str, str], cells: list[str], capped: bool) -> "Resume":
        kept = read_kept(batch_dir, judge, capped)
        return cls(batch_dir, judge, kept, earlier_labels(batch_dir, cells, judge, kept))

    def label_of(self, cell: str, sha: Optional[str]) -> Optional[dict[str, Any]]:
        return None if sha is None else self.earlier.get((cell, sha))

    def keep(self, cell: str, record: dict[str, Any]) -> None:
        """Hold a labelled record of a cell not written yet until the cell's file is."""
        sha = record.get("prompt_sha256")
        if record.get("label") is not None and sha:
            held = self.kept.pending.setdefault(cell, [])
            held[:] = [r for r in held if r.get("prompt_sha256") != sha] + [record]

    def hold_earlier(self, cell: str) -> None:
        """Hold every label an earlier run left for the cell, also of the pairs after a stop, before its file goes."""
        held = self.kept.pending.setdefault(cell, [])
        held[:] = _held(held, [record for (c, _), record in self.earlier.items() if c == cell])

    def hand_back(self, cell: str, own: bool = False) -> None:
        """Before the cell's file is replaced or removed: the labels another judge left in it go to that judge's
        pending records, so a later run of that judge takes them with no call (a switch A, B, A pays for none
        again). An entry of that judge that cannot be read is left as it is: its spend counts more than labels.
        ``own``: this judge's labels too, for a cell the run does not judge (a stale one); only before any call,
        since the save writes the earlier runs' totals."""
        writer, pairs = _cell_file(self.batch_dir / cell / HITS_JUDGED)
        records = [r for r in pairs if _reusable(r)]
        if writer is None or (writer == self.judge and not own) or not records:
            return
        if writer == self.judge:
            self.kept.pending[cell] = _held(self.kept.pending.get(cell, []), records)
            save_kept(self.batch_dir, self.judge, self.kept)
            return
        try:
            other = read_kept(self.batch_dir, writer, capped=True)
        except InputError:
            return
        other.pending[cell] = _held(other.pending.get(cell, []), records)
        save_kept(self.batch_dir, writer, other)

    def save(self, spent_usd: float, calls: int, unpriced: int, written: Optional[str] = None) -> None:
        """Save the totals with this run's spend; ``written`` is a cell whose file now holds its records."""
        if written is not None:
            self.kept.pending.pop(written, None)
        totals = Kept(self.kept.spent_usd + spent_usd, self.kept.calls + calls, self.kept.unpriced + unpriced,
                      self.kept.pending)
        save_kept(self.batch_dir, self.judge, totals)
