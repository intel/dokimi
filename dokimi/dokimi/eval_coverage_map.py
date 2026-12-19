# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The eval-to-need map behind ``eval coverage`` (#331): which graph nodes each eval grades.

The map is a ``coverage_map.v1`` sidecar that dokimi owns. Nothing is written into the user's files, and nothing
in their files is read as a label. An entry is keyed by (source, id) and binds to the digest of the eval's text
and files, the graph's digest, the mapper model and the prompt version. A rerun with unchanged inputs reuses
every entry and makes no model call, so it gives the same report.

Method: the strict mapper (one draw, the default) chosen by the experiments of issue #331. Draws above one take a
majority vote; a person's correction (``confirmed_by: user``) is kept while its eval and graph digests hold.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dokimi.artifacts import load_artifact, save_artifact
from dokimi.eval_coverage import EvalRow, Mapping, graph_digest
from dokimi.files import InputError
from dokimi.novelty.client import SpendCapReached, accepting, parse_json_object

KIND = "coverage_map"
PROMPT_VERSION = "eval-coverage-map.v1"
SYSTEM = "You map one agent-skill eval onto the nodes of a need graph. Reply with JSON only."
RULE = ("Pick only the nodes this eval directly tests: nodes that the expected output must show the agent "
        "handling correctly. Usually one to four nodes. If no node in the graph is what this eval tests, "
        "return an empty list.")
DEFAULT_MAP_NAME = "coverage-map.json"
#: The mapper reads at most this much of an eval (cost bound); the digest covers all of it.
MAPPER_TEXT_LIMIT = 4000


def mapper_prompt(graph: dict, row: EvalRow) -> str:
    nodes = "\n".join(f"{n['id']}: {n['text']}" for n in graph["nodes"])
    return (f"NEED GRAPH (id: need)\n{nodes}\n\nEVAL\n{row.text[:MAPPER_TEXT_LIMIT]}\n\n{RULE}\n"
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


def _ask(client: Any, graph: dict, row: EvalRow, draws: int) -> list[set[str]]:
    sets: list[set[str]] = []
    for draw in range(draws):
        try:
            reply = client.text(mapper_prompt(graph, row), system=SYSTEM, accept=accepting(_nodes_reply),
                                draw=draw)
            sets.append(set(_nodes_reply(reply)["nodes"]))
        except ValueError as exc:
            raise InputError(f"the mapper gave no usable reply for {row.source} eval {row.id!r}: {exc}") from exc
    return sets


def _fresh(entry: dict, row: EvalRow, gd: str, model: str, draws: int) -> bool:
    if entry.get("row_digest") != row.digest or entry.get("graph_digest") != gd:
        return False
    if entry.get("confirmed_by") == "user":
        return True
    return (entry.get("model") == model and entry.get("prompt_version") == PROMPT_VERSION
            and entry.get("draws") == draws)


def read_map(path: Path) -> dict[tuple[str, str], dict]:
    """The entries of an existing map, keyed by (source, id); empty when there is no map yet."""
    if not path.exists():
        return {}
    data = load_artifact(KIND, path)
    return {(e["source"], e["id"]): e for e in data["entries"]}


@dataclass
class Built:
    entries: list[dict]
    mapper: dict
    failed: list[dict]  # rows the mapper gave no usable reply for: not in entries, not in the report


def _keep_correction(prev: dict | None, entries: list[dict]) -> None:
    """A person's correction survives a run that could not map its row: the entry is kept as it was."""
    if prev is not None and prev.get("confirmed_by") == "user":
        entries.append(prev)


def build(graph: dict, rows: list[EvalRow], previous: dict[tuple[str, str], dict], *, client: Any,
          model: str, draws: int, corrections: dict[tuple[str, str], list[str]]) -> Built:
    """Entries for every row: a correction, a fresh earlier entry, or a new mapping. Rows gone from the input drop out.

    A spend cap (or a stop) ends the run early: the mappings paid for so far are kept, the rows it did not reach
    have no entry (``mapper["unmapped"]``) and ``mapper["stopped"]`` names the reason. A rerun maps only those rows.
    """
    gd = graph_digest(graph)
    order = {n["id"]: i for i, n in enumerate(graph["nodes"])}
    entries: list[dict] = []
    failed: list[dict] = []
    stopped: str | None = None
    stale = mapped = reused = unknown = 0
    for row in rows:
        key = (row.source, row.id)
        prev = previous.get(key)
        entry: dict[str, Any]
        if key in corrections:
            nodes = corrections[key]
            entry = {"source": row.source, "id": row.id, "row_digest": row.digest, "graph_digest": gd,
                     "model": None, "prompt_version": None, "draws": None, "nodes": nodes,
                     "confirmed_by": "user", "agreement": None}
        elif prev is not None and _fresh(prev, row, gd, model, draws):
            entry = prev
            reused += 1
        elif stopped is not None:  # the run is over: this row needs a call, so it waits for the next run
            _keep_correction(prev, entries)
            continue
        else:
            if prev is not None and prev.get("confirmed_by") == "user":
                stale += 1  # the eval or the graph moved under a person's correction: it is re-mapped, and reported
            try:
                sets = _ask(client, graph, row, draws)
            except InputError as exc:  # keep the paid mappings of the other rows; a rerun maps this one
                failed.append({"source": row.source, "id": row.id, "reason": str(exc)})
                _keep_correction(prev, entries)  # its digest is stale; the rerun re-maps it
                continue
            except SpendCapReached as exc:  # paid for: the earlier rows stay mapped; this row and the rest do not
                stopped = exc.reason
                _keep_correction(prev, entries)
                continue
            valid = [{n for n in s if n in order} for s in sets]
            unknown += sum(len(s) - len(v) for s, v in zip(sets, valid, strict=True))
            entry = {"source": row.source, "id": row.id, "row_digest": row.digest, "graph_digest": gd,
                     "model": model, "prompt_version": PROMPT_VERSION, "draws": draws,
                     "nodes": sorted(_majority(valid), key=lambda n: order[n]), "confirmed_by": "model",
                     "agreement": _agreement(valid)}
            mapped += 1
        entries.append({**entry, "nodes": sorted(entry["nodes"], key=lambda n: order.get(n, len(order)))})
    removed = len(set(previous) - {(r.source, r.id) for r in rows})
    mapped_keys = {(e["source"], e["id"]) for e in entries}
    unmapped = sum((r.source, r.id) not in mapped_keys for r in rows)
    model_entries = [e for e in entries if e["confirmed_by"] == "model" and e["agreement"] is not None]
    split = [e["id"] for e in model_entries if e["agreement"] < 1.0]
    mapper = {"model": model, "prompt_version": PROMPT_VERSION, "draws": draws,
              "mapped": mapped, "reused": reused, "user_confirmed": sum(e["confirmed_by"] == "user" for e in entries),
              "stale_confirmations": stale, "removed_entries": removed, "unknown_nodes": unknown,
              "mean_agreement": (round(sum(e["agreement"] for e in model_entries) / len(model_entries), 4)
                                 if model_entries else None),
              "split_evals": split,
              "noise": round(len(split) / len(model_entries), 4) if model_entries else None,
              "unmapped": unmapped, "stopped": stopped}
    return Built(entries, mapper, failed)


def write_map(path: Path, entries: list[dict]) -> None:
    save_artifact(KIND, {"artifact_name": KIND, "entries": entries}, path)


def mappings(entries: list[dict]) -> list[Mapping]:
    return [Mapping(id=e["id"], source=e["source"], nodes=tuple(e["nodes"]), confirmed_by=e["confirmed_by"],
                    agreement=e["agreement"]) for e in entries]


def default_map_path(graph_path: Path) -> Path:
    return graph_path.resolve().parent / DEFAULT_MAP_NAME


def covered_nodes(graph: dict, rows: list[EvalRow], path: Path) -> set[str]:
    """The graph nodes the evals grade, read from the map without any model call.

    Raises ``InputError`` when an eval has no entry for this graph and eval text: the map has to be built first
    with ``dokimi eval coverage``.
    """
    entries = read_map(path)
    gd = graph_digest(graph)
    missing = []
    nodes: set[str] = set()
    for row in rows:
        entry = entries.get((row.source, row.id))
        if entry is None or entry["row_digest"] != row.digest or entry["graph_digest"] != gd:
            missing.append(f"{row.source}:{row.id}")
        else:
            nodes.update(entry["nodes"])
    if missing:
        raise InputError(f"{len(missing)} eval(s) not mapped to this graph in {path} ({', '.join(missing[:5])}"
                         f"{', ...' if len(missing) > 5 else ''}); run `dokimi eval coverage` on the evals first")
    return nodes
