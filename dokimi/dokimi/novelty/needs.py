# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Build the need graph from *outside* the artifact, and match atoms into it.

The rule this module exists to enforce: **an artifact must not define both the problem
scope and its own relevance to it.** :func:`build_need_graph` takes a name and a
description and nothing else. It never receives the body, so an artifact cannot make
itself relevant by asserting what matters.

That constraint is what produces a category similarity cannot express. In the study 100
of 1076 nodes were deliberately labelled ``out_of_scope``, and 1.3% of atoms best-matched
one of them — text answering a question the artifact's own task does not pose. The graph
is also not a dressed-up embedding ranking: correlation between graph-derived relevance
and top retrieval similarity was 0.368, and the two rankings disagreed on 57% of the top
quartile.

Path classes carry the relevance weights, and ``rare_critical`` is weighted at the top
on purpose: those needs are the ones whose value is conditional on a failure, which is
exactly what a value-ranking shortener discards.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .atoms import Atom
from .client import LLMClient, note_failed_call
from .retention import lexical_overlap

NODE_TYPES = ("intent", "evidence", "action", "constraint", "decision")
PATH_CLASSES = ("core", "branch", "rare_critical", "supporting", "out_of_scope")

# Relevance weight per path class. `out_of_scope` is 0.0 by definition: an atom matching
# only there is not relevant, however well-written it is.
PATH_WEIGHTS = {
    "core": 1.0,
    "rare_critical": 1.0,
    "branch": 0.7,
    "supporting": 0.4,
    "out_of_scope": 0.0,
}

_GRAPH_SYSTEM = (
    "You model what a practitioner needs in order to finish a task. You work only from "
    "the task's name and one-line description; you do not have, and must not assume, any "
    "document that answers it."
)

_GRAPH_PROMPT = """\
TASK NAME: {name}
TASK DESCRIPTION: {description}

Model what someone must know, check, decide or avoid to finish this task. Work only from
the name and description above.

Include some nodes that a document on this topic might plausibly cover but that this
task does *not* require — label those "out_of_scope". They are the negative controls.

node types: {types}
path classes: {classes}
  - core: needed on the normal path
  - branch: needed on a common variant
  - rare_critical: rarely needed, expensive to get wrong
  - supporting: nice to have
  - out_of_scope: not required by this task

Return ONLY JSON:
{{"nodes": [{{"id": "n1", "text": "...", "type": "intent", "path_class": "core"}}],
  "edges": [{{"from": "n1", "to": "n2", "kind": "requires"}}]}}
"""

def _prompt_version(system: str, prompt: str) -> str:
    return "sha256:" + hashlib.sha256((system + "\0" + prompt).encode("utf-8", errors="surrogatepass")).hexdigest()


def prompt_version() -> str:
    """The hash of the prompt the model sees: the template with the node types and path classes filled in."""
    filled = _GRAPH_PROMPT.format(name="{name}", description="{description}",
                                  types=", ".join(NODE_TYPES), classes=", ".join(PATH_CLASSES))
    return _prompt_version(_GRAPH_SYSTEM, filled)


# Recorded in a saved graph's provenance: a graph built under another prompt is another graph.
PROMPT_VERSION = prompt_version()


@dataclass
class NeedNode:
    """One thing the task requires (or explicitly does not)."""

    id: str
    text: str
    type: str = "intent"
    path_class: str = "core"
    confirmed_by: str = "hypothesis"  # "user" once a person confirmed it (need_graph.v1)

    @property
    def weight(self) -> float:
        """Relevance weight of this node's path class."""
        return PATH_WEIGHTS.get(self.path_class, 0.4)

    def as_dict(self) -> dict:
        """Serializable form."""
        return {"id": self.id, "text": self.text, "type": self.type,
                "path_class": self.path_class, "confirmed_by": self.confirmed_by}


_NODE_FIELDS = frozenset(NeedNode.__dataclass_fields__)


@dataclass
class NeedGraph:
    """The independently-built need model for one artifact."""

    artifact_name: str
    description: str
    nodes: list[NeedNode] = field(default_factory=list)
    edges: list[dict] = field(default_factory=list)
    provenance: dict = field(default_factory=dict)

    def task_statement(self) -> str:
        """A task description for the value judge, built without the artifact body."""
        core = [n.text for n in self.nodes if n.path_class in ("core", "rare_critical")]
        head = f"{self.artifact_name}: {self.description}"
        return head if not core else head + "\nRequired along the way:\n- " + "\n- ".join(core[:25])

    def summary(self) -> dict:
        """Node/edge statistics for the artifact."""
        return {
            "nodes": len(self.nodes),
            "edges": len(self.edges),
            "by_type": {t: sum(1 for n in self.nodes if n.type == t) for t in NODE_TYPES},
            "by_path_class": {
                c: sum(1 for n in self.nodes if n.path_class == c) for c in PATH_CLASSES
            },
        }

    def as_dict(self) -> dict:
        """Serializable form."""
        return {
            "artifact_name": self.artifact_name,
            "description": self.description,
            "nodes": [n.as_dict() for n in self.nodes],
            "edges": list(self.edges),
            **({"provenance": dict(self.provenance)} if self.provenance else {}),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "NeedGraph":
        """Rebuild a graph from :meth:`as_dict` output."""
        return cls(
            artifact_name=data.get("artifact_name", ""),
            description=data.get("description", ""),
            nodes=[NeedNode(**{k: v for k, v in row.items() if k in _NODE_FIELDS})
                   for row in data.get("nodes", [])],
            edges=list(data.get("edges", [])),
            provenance=dict(data.get("provenance") or {}),
        )


def build_need_graph(name: str, description: str, *, client: LLMClient, strict: bool = False,
                     failed: list[str] | None = None, draw: int = 0) -> NeedGraph:
    """Build a need graph from an artifact's name and description **only**.

    The signature is the guarantee: there is no parameter through which the body could
    reach the graph author. A failed call builds an empty graph, or raises when ``strict``.
    A call that raised adds ``need graph call: Type: message`` to ``failed``, when given; a reply
    that is no JSON or holds no usable node does not.
    """
    graph = NeedGraph(artifact_name=name, description=description)
    try:
        data = client.json_object(
            _GRAPH_PROMPT.format(
                name=name, description=description,
                types=", ".join(NODE_TYPES), classes=", ".join(PATH_CLASSES),
            ),
            system=_GRAPH_SYSTEM,
            usable=_has_a_node,
            strict=False,
            draw=draw,
        )
    except Exception as exc:
        if strict:
            raise
        note_failed_call(failed, "need graph call", exc)
        return graph
    return graph_from_reply(name, description, data)


def graph_from_reply(name: str, description: str, data: dict) -> NeedGraph:
    """The graph a model reply (its parsed JSON object) holds: the usable nodes and the edges between them."""
    graph = NeedGraph(artifact_name=name, description=description)
    raw_nodes = data.get("nodes")
    nodes: list = raw_nodes if isinstance(raw_nodes, list) else []
    # Every explicit id, rejected rows included, is reserved before any repair, so a repaired or
    # default id never takes a later node's id or the id an edge to a rejected node names.
    reserved = {str(row["id"]) for row in nodes if isinstance(row, dict) and row.get("id")}
    rows = [(index, row, text) for index, row in enumerate(nodes, start=1)
            if (text := _text(row)) is not None]
    taken: set[str] = set()
    for index, row, text in rows:
        node_type = _label(row.get("type", "intent"))
        path_class = _label(row.get("path_class", "core"))
        graph.nodes.append(NeedNode(
            id=_unique_id(str(row.get("id") or f"n{index}"), index, taken, reserved,
                          explicit=bool(row.get("id"))),
            text=text,
            type=node_type if node_type in NODE_TYPES else "intent",
            path_class=path_class if path_class in PATH_CLASSES else "supporting",
        ))
    known = {node.id for node in graph.nodes}
    raw_edges = data.get("edges")
    edges: list = raw_edges if isinstance(raw_edges, list) else []
    graph.edges = [
        {"from": str(e.get("from")), "to": str(e.get("to")), "kind": str(e.get("kind", "requires"))}
        for e in edges
        if isinstance(e, dict) and str(e.get("from")) in known and str(e.get("to")) in known
    ]
    return graph


GOAL_LABEL = re.compile(r"\s*goal\s*:", re.IGNORECASE)


def drop_goal_nodes(graph: NeedGraph) -> int:
    """Remove the node the model labels as the task's overall goal (``Goal: ...``); return how many went.

    The node restates the description, so no eval grades it as a sub-need. In the intel/skills graphs
    (#2182 run) it was n1, a core node, in 13 of 17 skills, and uncovered in 15 of 17. The prompt is shared
    with the novelty command, which is why the fix is a filter here and not a change to the prompt.
    """
    goals = {n.id for n in graph.nodes if GOAL_LABEL.match(n.text)}
    if goals:
        graph.nodes = [n for n in graph.nodes if n.id not in goals]
        graph.edges = [e for e in graph.edges if e["from"] not in goals and e["to"] not in goals]
    return len(goals)


def _label(value) -> str:
    """``"Rare-Critical"`` as ``rare_critical``: a model's casing must not cost a node its weight."""
    return str(value).strip().lower().replace("-", "_").replace(" ", "_")


def _unique_id(node_id: str, index: int, taken: set[str], reserved: set[str], *,
               explicit: bool) -> str:
    """The model's id, or a fresh ``n<index>[-k]`` when it repeats one: the coverage map points at one node per id.

    A fresh or default (not ``explicit``) id is never one of the ``reserved`` explicit ids of the
    graph, so an edge that names that explicit id still lands on the node that owns it."""
    candidate, k = node_id, 1
    while candidate in taken or ((candidate != node_id or not explicit) and candidate in reserved):
        candidate, k = f"n{index}-{k}", k + 1
    taken.add(candidate)
    return candidate


def _text(row) -> str | None:
    """A node's text when it is a non-empty string. A null is no node: ``str(None)`` freezes as ``None``."""
    value = row.get("text") if isinstance(row, dict) else None
    return value.strip() if isinstance(value, str) and value.strip() else None


def _has_a_node(reply: dict) -> bool:
    """Cache only a graph with a node in it: an object with none builds an empty graph."""
    nodes = reply.get("nodes")
    return isinstance(nodes, list) and any(_text(row) is not None for row in nodes)


def match_atoms(atoms: list[Atom], graph: NeedGraph) -> dict[str, dict]:
    """Match each atom to its best-fitting need node.

    Lexical matching is used deliberately: the graph's *labels* carry the relevance
    signal, and the failure mode that lexical matching cannot see — reversal — is not
    reachable here, because a node is a need, not a claim to contradict. Atoms whose best
    match is ``out_of_scope`` are reported as such rather than dropped.
    """
    out: dict[str, dict] = {}
    for atom in atoms:
        best: tuple[float, NeedNode | None] = (0.0, None)
        for node in graph.nodes:
            score = max(
                lexical_overlap(node.text, atom.statement),
                lexical_overlap(atom.statement, node.text),
            )
            if score > best[0]:
                best = (score, node)
        score, match = best
        out[atom.id] = {
            "node_id": match.id if match else None,
            "path_class": match.path_class if match else None,
            "score": round(score, 4),
            "relevance": round(score * match.weight, 4) if match else 0.0,
            "out_of_scope": bool(match and match.path_class == "out_of_scope"),
        }
    return out


def relevance_summary(matches: dict[str, dict]) -> dict:
    """Aggregate the atom→need matching."""
    total = len(matches)
    oos = sum(1 for row in matches.values() if row["out_of_scope"])
    unmatched = sum(1 for row in matches.values() if row["node_id"] is None)
    return {
        "n_atoms_matched": total - unmatched,
        "n_atoms_unmatched": unmatched,
        "out_of_scope_atoms": oos,
        "frac_out_of_scope": round(oos / total, 4) if total else 0.0,
        "mean_relevance": round(
            sum(row["relevance"] for row in matches.values()) / total, 4
        ) if total else 0.0,
    }


def load_graph(path) -> NeedGraph:
    """Read a need graph file (the ``need_graph.v1`` JSON that ``eval graph`` writes)."""
    return NeedGraph.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
