# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""JSON and Markdown renderings of a :class:`dokimi.external.similar.SimilarResult` (``catalog similar``)."""

from __future__ import annotations

from collections import defaultdict
from typing import Sequence

from dokimi.artifacts import SCHEMA_VERSIONS
from dokimi.external.similar import SimilarResult

ARTIFACT_KIND = "catalog_similar"
SCHEMA = SCHEMA_VERSIONS[ARTIFACT_KIND]
MARKDOWN_CLUSTER_LIMIT = 20  # clusters in the Markdown table; the JSON sidecar keeps every cluster
CHAIN_WARN_SIZE = 20  # a cluster this large is usually a chain of links, not a family of similar skills


def _copies_by_rep(result: SimilarResult) -> dict[int, list[int]]:
    copies: dict[int, list[int]] = defaultdict(list)
    for i, rep in enumerate(result.plan.rep_of):
        if rep != i:
            copies[rep].append(i)
    return copies


def to_dict(result: SimilarResult, skipped: Sequence[tuple[str, str]] = ()) -> dict:
    """The sidecar: every cluster, accepted edge, duplicate group and ``skipped`` (label, reason), and the stage timings."""
    units = result.units
    copies = _copies_by_rep(result)
    return {
        "schema_version": SCHEMA,
        "params": result.params,
        "counts": result.counts(),
        "seconds": result.seconds,
        **({"skipped": [{"label": label, "reason": reason} for label, reason in skipped]} if skipped else {}),
        "duplicate_groups": [
            {"representative": units[rep].label, "copies": [
                {"label": units[i].label, "kind": result.plan.kind[i]} for i in copies[rep]]}
            for rep in sorted(copies)
        ],
        "clusters": [
            {
                "id": c.cluster_id,
                "size": len(c.representatives),
                "representatives": [units[i].label for i in c.representatives],
                "members": [
                    {"label": units[i].label, "name": units[i].name, "kind": result.plan.kind[i],
                     "dup_of": units[result.plan.rep_of[i]].label if result.plan.rep_of[i] != i else None}
                    for i in c.members
                ],
                "top_terms": list(c.top_terms),
                "max_cosine": round(c.max_cosine, 4),
            }
            for c in result.clusters
        ],
        "edges": [
            {"a": units[e.a].label, "b": units[e.b].label, "cosine": round(e.cosine, 4),
             "trigger_jaccard": round(e.trigger_jaccard, 4), "shared_triggers": list(e.shared_triggers)}
            for e in result.edges
        ],
    }


def _count_line(result: SimilarResult) -> str:
    c = result.counts()
    return (f"{c['units']} skills: {c['exact_copies']} exact and {c['near_copies']} near copies collapsed "
            f"({c['representatives']} representatives, {c['duplicate_groups']} with copies); "
            f"{c['edges']} candidate pairs; {c['clusters']} clusters over {c['clustered_representatives']} skills.")


def to_markdown(result: SimilarResult, skipped: Sequence[tuple[str, str]] = ()) -> str:
    """A summary line and a table of the largest clusters; ``to_dict`` has the rest."""
    lines = [f"# Similar skills ({SCHEMA})", "", _count_line(result), ""]
    if skipped:
        lines += [f"Skipped because they do not load, and in none of these counts: {len(skipped)}.", ""]
    lines += ["Clusters are candidates for a reviewer, not confusion findings (#424: similarity did not predict routing).",
              "", "| # | skills | copies | members | shared terms | max cosine |", "|---|---|---|---|---|---|"]
    ranked = sorted(result.clusters, key=lambda c: (-len(c.representatives), c.cluster_id))
    for c in ranked[:MARKDOWN_CLUSTER_LIMIT]:
        names = ", ".join(result.units[i].label for i in c.representatives)
        copies = len(c.members) - len(c.representatives)
        lines.append(f"| {c.cluster_id} | {len(c.representatives)} | {copies} | {names} | "
                     f"{', '.join(c.top_terms)} | {c.max_cosine:.2f} |")
    if ranked and len(ranked[0].representatives) > CHAIN_WARN_SIZE:
        lines.append(f"\nThe largest cluster has {len(ranked[0].representatives)} skills: connected components chain "
                     "through shared terms. Read its edges in the JSON, or rerun with --same-domain.")
    if len(ranked) > MARKDOWN_CLUSTER_LIMIT:
        lines.append(f"\n{len(ranked) - MARKDOWN_CLUSTER_LIMIT} more clusters in the JSON.")
    return "\n".join(lines) + "\n"
