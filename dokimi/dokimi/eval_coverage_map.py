# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The eval-to-need map behind ``eval coverage`` (#331): which graph nodes each eval grades.

The map is a ``coverage_map.v1`` sidecar that dokimi owns. Nothing is written into the user's files, and nothing
in their files is read as a label. An entry is keyed by (graph path, source path, id) and binds to the digest of the eval's text
and files, the graph's digest, the mapper model and the prompt version. A rerun with unchanged inputs reuses
every entry and makes no model call, so it gives the same report.

Method: the strict mapper (one draw, the default) chosen by the experiments of issue #331. Draws above one take a
majority vote; a person's correction (``confirmed_by: user``) is kept while its eval and graph digests hold.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from collections.abc import Callable, Iterator, Sequence, Set
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dokimi.artifacts import load_artifact, save_artifact
from dokimi.eval_coverage import MAPPER_TEXT_LIMIT, EvalRow, MapKey, Mapping, graph_digest, relative_map_path
from dokimi.files import InputError
from dokimi.harnesses.solver_stream import redact
from dokimi.novelty.client import SpendCapReached, accepting, parse_json_object
from dokimi.novelty.routing_stop import PERMANENT_REASON, is_run_wide

KIND = "coverage_map"
PROMPT_VERSION = "eval-coverage-map.v1"
SYSTEM = "You map one agent-skill eval onto the nodes of a need graph. Reply with JSON only."
#: Names of environment variables whose values are credentials (the same rule the run records use).
_SECRET_NAME = re.compile(r"TOKEN|PASSWORD|PASSWD|AUTH|SECRET|KEY|PROXY", re.IGNORECASE)


def secrets_scrubber() -> Callable[[str], str]:
    """A scrubber for text that may carry a provider error: the values of the credential variables are hidden."""
    values = [v for k, v in os.environ.items() if _SECRET_NAME.search(k)]
    return lambda text: redact(text, values)
RULE = ("Pick only the nodes this eval directly tests: nodes that the expected output must show the agent "
        "handling correctly. Usually one to four nodes. If no node in the graph is what this eval tests, "
        "return an empty list.")
DEFAULT_MAP_NAME = "coverage-map.json"


def mapper_prompt(graph: dict, row: EvalRow) -> str:
    nodes = "\n".join(f"{n['id']}: {n['text']}" for n in graph["nodes"])
    grader = f"\n\nVERIFIER\n{row.grader}" if row.grader else ""
    text = row.text[:MAPPER_TEXT_LIMIT - len(grader)] + grader
    return (f"NEED GRAPH (id: need)\n{nodes}\n\nEVAL\n{text}\n\n{RULE}\n"
            'Reply ONLY JSON: {"nodes": ["n1", "n2"]}')


def _nodes_reply(reply: str) -> dict:
    data = parse_json_object(reply, strict=False)
    if not isinstance(data.get("nodes"), list) or not all(isinstance(n, str) for n in data["nodes"]):
        raise ValueError('reply is not {"nodes": [...]}')
    return data


def _majority(draws: list[set[str]]) -> set[str]:
    need = len(draws) // 2 + 1
    counts = Counter(n for d in draws for n in d)
    return {n for n, c in counts.items() if c >= need}


def _agreement(draws: list[set[str]]) -> float | None:
    """Mean pairwise Jaccard of the draws; None for one draw, where agreement is not defined."""
    if len(draws) < 2:
        return None
    pairs = [(a, b) for i, a in enumerate(draws) for b in draws[i + 1:]]
    return round(sum(1.0 if not (a | b) else len(a & b) / len(a | b) for a, b in pairs) / len(pairs), 4)


def _ask(client: Any, graph: dict, row: EvalRow, draws: int, sets: list[set[str]]) -> None:
    """Ask for the draws ``sets`` does not hold yet. Each paid reply is appended as it arrives, so a stop keeps it."""
    for draw in range(len(sets), draws):
        try:
            reply = client.text(mapper_prompt(graph, row), system=SYSTEM, accept=accepting(_nodes_reply),
                                draw=draw)
            sets.append(set(_nodes_reply(reply)["nodes"]))
        except ValueError as exc:
            raise InputError(f"the mapper gave no usable reply for {row.source} eval {row.id!r}: {exc}") from exc


def map_once(client: Any, graph: dict, row: EvalRow) -> set[str]:
    """The nodes one eval grades, by one draw of the strict mapper: the self-check of a draft (``eval_drafts``)."""
    sets: list[set[str]] = []
    _ask(client, graph, row, 1, sets)
    return sets[0]


def _fresh(entry: dict, row: EvalRow, gd: str, model: str, draws: int) -> bool:
    if entry.get("row_digest") != row.digest or entry.get("graph_digest") != gd:
        return False
    if entry.get("confirmed_by") == "user":
        return True
    return (entry.get("model") == model and entry.get("prompt_version") == PROMPT_VERSION
            and entry.get("draws") == draws)


def read_map(path: Path) -> dict[MapKey, dict]:
    """The entries of an existing map, keyed by source, id and the source and graph paths when present."""
    return _records(path, "entries")


def _records(path: Path, name: str) -> dict[MapKey, dict]:
    if not path.exists():
        return {}
    data = load_artifact(KIND, path)
    return {_entry_key(record): record for record in data.get(name, [])}


def _former_graph_path(records: tuple[dict[MapKey, dict], ...], row: EvalRow, digest: str, root: Path) -> str | None:
    locations = {(key[3], entry["graph_digest"], entry.get("graph_file_id"))
                 for group in records for key, entry in group.items() if len(key) == 4}
    if row.graph_file_id is None or any(path == row.graph_path for path, _, _ in locations):
        return None
    candidates = {path for path, saved_digest, identity in locations
                  if saved_digest == digest and identity == row.graph_file_id}
    missing = {old for old in candidates if not (root / old).exists()}
    return missing.pop() if len(missing) == 1 else None


def read_for_graph(path: Path, row: EvalRow | None, digest: str) -> tuple[dict[MapKey, dict], dict[MapKey, dict]]:
    """Reuse a relocated graph's namespace when its old location is gone and the move is unambiguous."""
    entries, pending = read_map(path), read_pending(path)
    if row is None or row.graph_path is None:
        return entries, pending
    map_root = path.resolve().parent
    old_path = _former_graph_path((entries, pending), row, digest, map_root)
    if old_path is None:
        return entries, pending
    old_root, new_root = (map_root / old_path).parent, (map_root / row.graph_path).parent
    for group in (entries, pending):
        for key in [key for key in group if len(key) == 4 and key[3] == old_path]:
            entry = {**group.pop(key), "graph_path": row.graph_path}
            # A source may still exist even if the graph's previous parent directory is gone.
            source = Path(os.path.normpath(old_root / entry["source_path"]))
            if source.exists():
                entry["source_path"] = relative_map_path(source, new_root)
            group[_entry_key(entry)] = entry
    return entries, pending


def _entry_key(entry: dict) -> MapKey:
    if "source_path" in entry:
        if "graph_path" in entry:
            return entry["source"], entry["id"], entry["source_path"], entry["graph_path"]
        return entry["source"], entry["id"], entry["source_path"]
    return entry["source"], entry["id"]


def _identity(row: EvalRow) -> dict[str, str]:
    identity = {"source": row.source, "id": row.id}
    if row.source_path is not None:
        identity["source_path"] = row.source_path
    if row.graph_path is not None:
        identity["graph_path"] = row.graph_path
    if row.graph_file_id is not None:
        identity["graph_file_id"] = row.graph_file_id
    return identity


def _legacy_records(records: dict[MapKey, dict], row: EvalRow) -> Iterator[dict | None]:
    return (records.get(key) for key in row.legacy_keys)


def _lookup_key(records: dict[MapKey, dict], row: EvalRow) -> MapKey:
    if row.map_key in records:
        return row.map_key
    # Exact digest matches can reuse model work. A legacy correction has no proof of which suite and graph it belongs to.
    return next((key for key in row.legacy_keys
                 if key in records and records[key].get("confirmed_by") != "user"), row.map_key)


def _lookup(records: dict[MapKey, dict], row: EvalRow) -> dict | None:
    return records.get(_lookup_key(records, row))


def _unassigned_correction(previous: dict[MapKey, dict], row: EvalRow, gd: str) -> bool:
    if row.source_path is None or row.map_key in previous:
        return False
    return any(legacy is not None and legacy["confirmed_by"] == "user"
               and legacy["row_digest"] == row.digest and legacy["graph_digest"] == gd
               for legacy in _legacy_records(previous, row))


@dataclass
class Built:
    entries: list[dict]  # the mappings that hold for this run's rows: what the report reads
    kept: list[dict]     # existing mappings outside this report: kept on disk, never counted as covered
    pending: list[dict]  # the paid draws of rows no run has finished, for the rerun
    mapper: dict
    failed: list[dict]   # rows the mapper failed on: not in current, not in the report; a rerun maps them
    stop_error: str | None = None  # the provider error text of a permanent_error stop (the rows after it were not sent)
    unassigned_corrections: int = 0


def _sorted_entry(entry: dict, order: dict[str, int]) -> dict:
    return {**entry, "nodes": sorted(entry["nodes"], key=lambda n: order.get(n, len(order)))}


def _correction(row: EvalRow, gd: str, nodes: list[str]) -> dict:
    return {**_identity(row), "row_digest": row.digest, "graph_digest": gd,
            "model": None, "prompt_version": None, "draws": None, "nodes": nodes, "confirmed_by": "user",
            "agreement": None}


def _mapping(row: EvalRow, gd: str, model: str, draws: int, sets: list[set[str]], order: dict[str, int]):
    """The mapping a row's draws make, and how many nodes the mapper named that the graph does not have."""
    valid = [{n for n in s if n in order} for s in sets]
    unknown = sum(len(s) - len(v) for s, v in zip(sets, valid, strict=True))
    entry = {**_identity(row), "row_digest": row.digest, "graph_digest": gd, "model": model,
             "prompt_version": PROMPT_VERSION, "draws": draws, "nodes": sorted(_majority(valid), key=lambda n: order[n]),
             "confirmed_by": "model", "agreement": _agreement(valid)}
    return entry, unknown


def _pending_fresh(rec: dict, row: EvalRow, gd: str, model: str, draws: int) -> bool:
    return (rec.get("row_digest") == row.digest and rec.get("graph_digest") == gd and rec.get("model") == model
            and rec.get("prompt_version") == PROMPT_VERSION and rec.get("draws") == draws)


def _resume(rec: dict | None, row: EvalRow, gd: str, model: str, draws: int) -> list[set[str]]:
    """The paid draws of an earlier run that stopped on this row, when its digests and settings still hold."""
    if rec is None or not _pending_fresh(rec, row, gd, model, draws):
        return []
    return [set(s) for s in rec["sets"]][:draws]


@dataclass
class _Run:
    gd: str
    order: dict[str, int]
    model: str
    draws: int
    current: list[dict] = field(default_factory=list)
    kept: list[dict] = field(default_factory=list)
    pending: list[dict] = field(default_factory=list)
    failed: list[dict] = field(default_factory=list)
    stopped: str | None = None
    stop_error: str | None = None
    mapped: int = 0
    reused: int = 0
    stale: int = 0
    unknown: int = 0
    unassigned_corrections: int = 0

    def map_row(self, client: Any, graph: dict, row: EvalRow, prev: dict | None, resume: dict | None) -> None:
        sets = _resume(resume, row, self.gd, self.model, self.draws)
        if self.stopped is not None:  # the run is over: the row waits for the next one, with its paid draws
            return self.park(row, prev, sets)
        try:
            _ask(client, graph, row, self.draws, sets)
        except SpendCapReached as exc:
            self.stopped = exc.reason
            if exc.reply and not exc.truncated:
                try:
                    sets.append(set(_nodes_reply(exc.reply)["nodes"]))
                except ValueError:
                    pass  # the paid reply was unusable, so retain only earlier draws
            if len(sets) < self.draws:
                return self.park(row, prev, sets)
        except KeyboardInterrupt:
            self.stopped = "stopped"
            return self.park(row, prev, sets)
        except Exception as exc:  # noqa: BLE001 - any mapper failure (transports raise many types): the others still count
            scrub = secrets_scrubber()  # provider error text reaches the map run output and the report: hide the keys
            if is_run_wide(exc):  # no key, an unknown model, a refused account: every later row would fail the same way
                self.stopped, self.stop_error = PERMANENT_REASON, scrub(str(exc))[:200] or type(exc).__name__
                return self.park(row, prev, sets)
            text = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            self.failed.append({"source": row.source, "id": row.id, "reason": scrub(text)})
            return self.park(row, prev, sets)
        entry, unknown = _mapping(row, self.gd, self.model, self.draws, sets, self.order)
        self.current.append(_sorted_entry(entry, self.order))
        self.mapped += 1
        self.unknown += unknown

    def park(self, row: EvalRow, prev: dict | None, sets: list[set[str]]) -> None:
        """Keep the last mapping and any new draws for a row this run did not finish."""
        if prev is not None:
            self.kept.append(prev)
        if sets:
            self.pending.append({**_identity(row), "row_digest": row.digest,
                                 "graph_digest": self.gd, "model": self.model, "prompt_version": PROMPT_VERSION,
                                 "draws": self.draws, "sets": [sorted(s) for s in sets]})


def _unspent(pending: dict[MapKey, dict], rows: list[EvalRow], run: _Run, dropped: Set[MapKey]) -> list[dict]:
    """The earlier paid draws this run leaves in the map: those of other inputs, and those of a row it did not finish.

    A row this run did finish, or paid new draws for, needs its older draws no more. Draws made for another text of
    the eval or another graph can never be resumed. A record of an older map that lacks a source or graph path may
    belong to another suite, so it stays until a row resumes it or its eval is found to be deleted.
    """
    digests = {row.map_key: row.digest for row in rows}
    dropped = dropped | {_entry_key(record) for record in run.current + run.pending}
    return [record for key, record in pending.items() if key not in dropped and (
        key not in digests or (record["row_digest"], record["graph_digest"]) == (digests[key], run.gd))]


def build(graph: dict, rows: list[EvalRow], previous: dict[MapKey, dict], *, client: Any,
          model: str, draws: int, corrections: dict[MapKey, list[str]],
          pending: dict[MapKey, dict] | None = None,
          removed: frozenset[MapKey] = frozenset(),
          correction_rows: Sequence[EvalRow] = ()) -> Built:
    """Entries for this run, plus paid mappings and draws for rows outside this run.

    A spend cap (or a stop) ends the run early: the mappings paid for so far are kept, the rows it did not reach
    have no current entry (``mapper["unmapped"]``) and ``mapper["stopped"]`` names the reason. Draws paid for on a row
    the run did not finish are kept in ``pending``; a rerun passes them back and pays only for the rest. Draws made
    with another model or draw count stay there too, until the row is mapped or gets new draws. Any
    other mapper failure is listed in ``failed`` and the run goes on to the next row.
    Explicit corrections for rows excluded from the report are saved in ``kept``.
    """
    gd = graph_digest(graph)
    order = {n["id"]: i for i, n in enumerate(graph["nodes"])}
    keys = {row.map_key for row in rows}
    pending = pending or {}
    run = _Run(gd, order, model, draws)
    migrated: set[MapKey] = set()  # legacy records a row took over: its own entry replaces them
    resumed: set[MapKey] = set()
    for row in rows:
        key = row.map_key
        candidate_key = _lookup_key(previous, row)
        candidate = previous.get(candidate_key)
        if key in corrections:
            run.current.append(_sorted_entry(_correction(row, gd, corrections[key]), order))
        elif candidate is not None and _fresh(candidate, row, gd, model, draws):
            run.current.append(_sorted_entry({**candidate, **_identity(row)}, order))
            run.reused += 1
            migrated.add(candidate_key)
        else:
            prev = previous.get(key)
            run.unassigned_corrections += _unassigned_correction(previous, row, gd)
            if prev is not None and prev.get("confirmed_by") == "user":
                run.stale += 1  # the eval or the graph moved under a person's correction: counted as stale, even when a cap parks the row
            resume_key = _lookup_key(pending, row)
            if _resume(pending.get(resume_key), row, gd, model, draws):
                resumed.add(resume_key)
            run.map_row(client, graph, row, prev, pending.get(resume_key))
    kept_corrections = {row.map_key: _sorted_entry(_correction(row, gd, corrections[row.map_key]), order)
                        for row in correction_rows if row.map_key not in keys and row.map_key in corrections}
    replaced = keys | removed | kept_corrections.keys()
    run.kept = ([entry for key, entry in previous.items() if key not in replaced and key not in migrated]
                + run.kept + list(kept_corrections.values()))
    run.pending = _unspent(pending, rows, run, removed | resumed | kept_corrections.keys()) + run.pending
    current = run.current
    unmapped = len(rows) - len(current)
    model_entries = [e for e in current if e["confirmed_by"] == "model" and e["agreement"] is not None]
    split = [e["id"] for e in model_entries if e["agreement"] < 1.0]
    mapper = {"model": model, "prompt_version": PROMPT_VERSION, "draws": draws,
              "mapped": run.mapped, "reused": run.reused,
              "user_confirmed": sum(e["confirmed_by"] == "user" for e in current),
              "stale_confirmations": run.stale, "removed_entries": len(removed.intersection(previous)),
              "unknown_nodes": run.unknown,
              "mean_agreement": (round(sum(e["agreement"] for e in model_entries) / len(model_entries), 4)
                                 if model_entries else None),
              "split_evals": split,
              "noise": round(len(split) / len(model_entries), 4) if model_entries else None,
              "unmapped": unmapped, "stopped": run.stopped}
    return Built(current, run.kept, run.pending, mapper, run.failed, run.stop_error, run.unassigned_corrections)


def read_pending(path: Path) -> dict[MapKey, dict]:
    """The paid draws of rows an earlier run did not finish, keyed like completed map entries."""
    return _records(path, "pending")


def write_map(path: Path, entries: list[dict], pending: list[dict]) -> None:
    save_artifact(KIND, {"artifact_name": KIND, "entries": entries, "pending": pending}, path)


def write_recovery_map(path: Path, intended_path: Path, built: Built) -> None:
    """Reanchor graph paths before publishing the same maps and paid draws under a recovery directory."""
    origin, destination = intended_path.resolve().parent, path.resolve().parent

    def rebase(entries: list[dict]) -> list[dict]:
        return [
            {**entry, "graph_path": relative_map_path(origin / entry["graph_path"], destination)}
            if "graph_path" in entry else entry
            for entry in entries
        ]

    write_map(path, rebase(built.entries + built.kept), rebase(built.pending))


def mappings(entries: list[dict]) -> list[Mapping]:
    return [Mapping(id=e["id"], source=e["source"], nodes=tuple(e["nodes"]), confirmed_by=e["confirmed_by"],
                    agreement=e["agreement"]) for e in entries]


def default_map_path(graph_path: Path) -> Path:
    return graph_path.resolve().parent / DEFAULT_MAP_NAME


def _usable(entry: dict | None, row: EvalRow, gd: str, model: str | None) -> bool:
    """Whether a map entry holds for this eval text and graph; with ``model``, made by it (or confirmed by a person)."""
    if entry is None or entry["row_digest"] != row.digest or entry["graph_digest"] != gd:
        return False
    if model is None or entry["confirmed_by"] == "user":
        return True
    return entry["model"] == model and entry["prompt_version"] == PROMPT_VERSION


def fresh_entries(graph: dict, rows: list[EvalRow], path: Path, *, model: str | None = None) -> list[dict]:
    """The map's entries for ``rows``, read without any model call; each must hold for this graph and eval text.

    With ``model``, an entry the mapper made with another model (or another prompt version) does not count either.
    Raises ``InputError`` naming the evals with no usable entry: the map has to be built first with
    ``dokimi eval coverage``.
    """
    gd = graph_digest(graph)
    entries, _ = read_for_graph(path, rows[0] if rows else None, gd)
    found: list[dict] = []
    missing = []
    for row in rows:
        entry = _lookup(entries, row)
        if entry is not None and _usable(entry, row, gd, model):
            found.append(entry)
        else:
            missing.append(f"{row.source}:{row.id}")
    if missing:
        by = f" by {model}" if model else ""
        raise InputError(f"{len(missing)} eval(s) not mapped to this graph{by} in {path} ({', '.join(missing[:5])}"
                         f"{', ...' if len(missing) > 5 else ''}); run `dokimi eval coverage` on the evals first")
    return found


def covered_nodes(graph: dict, rows: list[EvalRow], path: Path) -> set[str]:
    """The graph nodes the evals grade, read from the map without any model call (see :func:`fresh_entries`)."""
    return {n for entry in fresh_entries(graph, rows, path) for n in entry["nodes"]}
