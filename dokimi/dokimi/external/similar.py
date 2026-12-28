# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Similar-skill candidates for a catalog too large to compare pairwise (intel/dokimi#424).

``catalog similar`` runs four stages, each timed: collapse exact and near copies
(:mod:`dokimi.external.similar_copies`); block each representative on the TF-IDF cosine of its
description, keeping the top-k neighbours (sparse products, chunked, so no n-by-n matrix is held);
filter the candidate pairs by that cosine and by the Jaccard overlap of their trigger words, and
optionally by domain; then split each connected component of the accepted pairs by average linkage, so
a chain of pairwise links does not join unrelated skills into one cluster.

Free and static: no model call and no embedding. Measured routing did not follow description
similarity (#424, 11-06), so every edge is a candidate for a reviewer or a paid routing run, never a
verdict. Clusters are not confusion findings.
"""

from __future__ import annotations

import math
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Sequence

import numpy as np
from scipy import sparse
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import squareform

from dokimi.external.description_overlap import STOP_WORDS
from dokimi.external.granularity import trigger_clauses
from dokimi.external.similar_copies import CopyPlan, collapse, find_root
from dokimi.files import InputError

DEFAULT_TOP_K = 10
COSINE_MIN = 0.25  # TF-IDF cosine of two descriptions below this is not a candidate pair
TRIGGER_JACCARD_MIN = 0.10  # Jaccard of two skills' trigger words; a pair needs at least this much
TRIGGER_MAX_DF = 0.01  # a trigger word in more than this share of skills is boilerplate ("test", "asks"), not a signal
TRIGGER_MAX_DF_FLOOR = 5  # ... and never fewer documents than this, so a small catalog keeps its words
COSINE_STRONG = 0.50  # a pair this close in description needs no shared trigger word (copy-like rewrites)
LINK_MIN = 0.25  # two groups of a component merge while the mean cosine between their skills is at least this
TOP_TERMS = 5  # shared terms reported per cluster
_BLOCK_ROWS = 512  # representatives per sparse product: bounds the dense block to 512 x n
_MAX_LINK_COMPONENT = 4096  # caps the float64 distance square at 128 MiB before linkage workspace
_WORD_RE = re.compile(r"\w+")


@dataclass(frozen=True)
class Unit:
    """One skill as the pipeline sees it: ``label`` names it in the output, ``domain`` groups it."""

    label: str
    name: str
    description: str
    body: str
    domain: str = ""


@dataclass(frozen=True)
class Edge:
    a: int  # index into the units, a < b
    b: int
    cosine: float
    trigger_jaccard: float
    shared_triggers: tuple[str, ...]


@dataclass
class Cluster:
    cluster_id: int
    representatives: tuple[int, ...]
    members: tuple[int, ...]  # representatives and their copies
    top_terms: tuple[str, ...]
    max_cosine: float


@dataclass
class SimilarResult:
    units: Sequence[Unit]
    plan: CopyPlan
    edges: tuple[Edge, ...]
    clusters: tuple[Cluster, ...]
    params: dict
    seconds: dict = field(default_factory=dict)

    def counts(self) -> dict:
        kinds = Counter(self.plan.kind)
        groups = Counter(self.plan.rep_of)
        reps = self.plan.representatives()
        return {
            "units": len(self.units),
            "exact_copies": kinds["exact"],
            "near_copies": kinds["near"],
            "representatives": len(reps),
            "duplicate_groups": sum(1 for r in reps if groups[r] > 1),
            "edges": len(self.edges),
            "clusters": len(self.clusters),
            "clustered_representatives": sum(len(c.representatives) for c in self.clusters),
        }


def _tokens(text: str) -> list[str]:
    return [w for w in _WORD_RE.findall(text.lower()) if len(w) >= 3 and w not in STOP_WORDS]


def _trigger_words(description: str) -> frozenset[str]:
    return frozenset(w for clause in trigger_clauses(description) for w in _tokens(clause))


def tfidf(texts: Sequence[str]) -> tuple[sparse.csr_matrix, list[str]]:
    """L2-normalised sparse TF-IDF rows (sublinear tf, smoothed idf) and the vocabulary they index."""
    vocab: dict[str, int] = {}
    rows, cols, vals = [], [], []
    for r, text in enumerate(texts):
        for term, count in Counter(_tokens(text)).items():
            rows.append(r)
            cols.append(vocab.setdefault(term, len(vocab)))
            vals.append(1.0 + math.log(count))
    n = len(texts)
    matrix = sparse.csr_matrix((vals, (rows, cols)), shape=(n, len(vocab)), dtype=np.float64)
    df = np.bincount(np.asarray(cols, dtype=np.int64), minlength=len(vocab)) if cols else np.zeros(0)
    idf = np.log((1 + n) / (1 + df)) + 1.0
    matrix = matrix @ sparse.diags(idf)
    norms = np.sqrt(np.asarray(matrix.multiply(matrix).sum(axis=1)).ravel())
    norms[norms == 0] = 1.0
    terms = [""] * len(vocab)
    for term, j in vocab.items():
        terms[j] = term
    return sparse.diags(1.0 / norms) @ matrix, terms


def top_k_pairs(matrix: sparse.csr_matrix, top_k: int, cosine_min: float, *, mutual: bool = False
                ) -> dict[tuple[int, int], float]:
    """Pairs (a < b) where one row is among the other's top-k neighbours with cosine >= *cosine_min*.

    ``mutual`` keeps a pair only when each row is in the other's top-k: a generic skill that every
    description resembles stops linking unrelated skills through itself.
    """
    n = matrix.shape[0]
    k = min(top_k, n - 1)
    directed = _directed_top_k(matrix, k, cosine_min) if k > 0 else {}
    if not mutual:
        return {(min(a, b), max(a, b)): score for (a, b), score in directed.items()}
    return {(a, b): score for (a, b), score in directed.items() if a < b and (b, a) in directed}


def _directed_top_k(matrix: sparse.csr_matrix, k: int, cosine_min: float) -> dict[tuple[int, int], float]:
    n = matrix.shape[0]
    found: dict[tuple[int, int], float] = {}
    transposed = matrix.T.tocsc()
    for start in range(0, n, _BLOCK_ROWS):
        block = (matrix[start:start + _BLOCK_ROWS] @ transposed).toarray()
        rows = np.arange(block.shape[0])
        block[rows, start + rows] = 0.0  # a skill is not its own neighbour
        best = np.argpartition(-block, k - 1, axis=1)[:, :k]
        scores = np.take_along_axis(block, best, axis=1)
        for r, c in zip(*np.nonzero(scores >= cosine_min), strict=True):
            found[(start + int(r), int(best[r, c]))] = float(scores[r, c])
    return found


def drop_boilerplate_triggers(triggers: list[frozenset[str]], max_df: float = TRIGGER_MAX_DF) -> list[frozenset[str]]:
    """Remove the trigger words that most skills share: they link unrelated skills, so they are not evidence."""
    n = len(triggers)
    cap = max(TRIGGER_MAX_DF_FLOOR, math.ceil(max_df * n))
    df = Counter(w for t in triggers for w in t)
    common = {w for w, count in df.items() if count > cap}
    return [t - common for t in triggers]


def _accepted_edges(units: Sequence[Unit], cosines: dict[tuple[int, int], float],
                    triggers: list[frozenset[str]], *, same_domain: bool, trigger_min: float,
                    cosine_strong: float) -> list[Edge]:
    """Pairs of representatives that pass the trigger-overlap filter (and the domain filter, when asked)."""
    edges = []
    for (a, b), cosine in sorted(cosines.items()):
        if same_domain and units[a].domain != units[b].domain:
            continue
        shared = triggers[a] & triggers[b]
        union = len(triggers[a] | triggers[b])
        jaccard = len(shared) / union if union else 0.0
        if (jaccard >= trigger_min and shared) or cosine >= cosine_strong:
            edges.append(Edge(a, b, cosine, jaccard, tuple(sorted(shared))))
    return edges


def _components(n: int, edges: Sequence[Edge]) -> dict[int, list[int]]:
    parent = list(range(n))
    for e in edges:
        ra, rb = find_root(parent, e.a), find_root(parent, e.b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find_root(parent, i), []).append(i)
    return {root: members for root, members in groups.items() if len(members) > 1}


def _average_link(members: Sequence[int], matrix: sparse.csr_matrix, link_min: float) -> list[list[int]]:
    """Split one component by average linkage on the description cosine of every pair, accepted or not."""
    if len(members) > _MAX_LINK_COMPONENT:
        raise InputError(
            f"catalog similar: a component has {len(members)} representatives, exceeding the "
            f"average-linkage limit of {_MAX_LINK_COMPONENT}. Rerun with --same-domain if it "
            "separates the component, or partition the catalog and scan each part separately."
        )
    rows = matrix[list(members)]
    distance = np.clip(1.0 - (rows @ rows.T).toarray(), 0.0, None)
    condensed = squareform(distance, checks=False)
    labels = fcluster(linkage(condensed, method="average"), 1.0 - link_min, criterion="distance")
    groups: dict[int, list[int]] = defaultdict(list)
    for member, label in zip(members, labels.tolist(), strict=True):
        groups[label].append(member)
    return [group for group in groups.values() if len(group) > 1]


def _top_terms(members: Sequence[int], matrix: sparse.csr_matrix, terms: list[str]) -> tuple[str, ...]:
    """Terms that more than one representative of the cluster uses, by total TF-IDF weight."""
    sub = matrix[list(members)]
    total = np.asarray(sub.sum(axis=0)).ravel()
    shared = np.asarray((sub > 0).sum(axis=0)).ravel() >= 2
    scores = np.where(shared, total, 0.0)
    order = np.argsort(-scores, kind="stable")[:TOP_TERMS]
    return tuple(terms[j] for j in order if scores[j] > 0)


def _clusters(units: Sequence[Unit], edges: Sequence[Edge], rep_ids: list[int], plan: CopyPlan,
              matrix: sparse.csr_matrix, terms: list[str], link_min: float = LINK_MIN) -> tuple[Cluster, ...]:
    members_of: dict[int, list[int]] = defaultdict(list)
    for i, rep in enumerate(plan.rep_of):
        members_of[rep].append(i)
    out = []
    groups = [g for members in _components(len(rep_ids), edges).values()
              for g in _average_link(members, matrix, link_min)]
    group_of = {i: k for k, members in enumerate(groups) for i in members}
    max_cosine: dict[int, float] = {}
    linked: set[int] = set()
    for edge in edges:
        k = group_of.get(edge.a)
        if k is not None and k == group_of.get(edge.b):
            max_cosine[k] = max(max_cosine.get(k, 0.0), edge.cosine)
            linked.update((edge.a, edge.b))
    # Only keep representatives with an accepted edge to another member of the same group.
    kept = {k: [i for i in groups[k] if i in linked] for k in max_cosine}
    for k in sorted(kept, key=lambda k: units[rep_ids[kept[k][0]]].label):
        members = kept[k]
        representatives = tuple(rep_ids[i] for i in members)
        all_members = tuple(sorted(i for r in representatives for i in members_of[r]))
        top = _top_terms(members, matrix, terms)
        out.append(Cluster(0, representatives, all_members, top, max_cosine[k]))
    for k, cluster in enumerate(out, start=1):
        cluster.cluster_id = k
    return tuple(out)


def similar(units: Sequence[Unit], *, top_k: int = DEFAULT_TOP_K, same_domain: bool = False,
            cosine_min: float = COSINE_MIN, trigger_min: float = TRIGGER_JACCARD_MIN,
            cosine_strong: float = COSINE_STRONG, mutual: bool = True,
            link_min: float = LINK_MIN) -> SimilarResult:
    """Collapse copies, find candidate pairs, filter them and cluster; ``units`` must be in path order."""
    seconds: dict[str, float] = {}
    started = time.perf_counter()
    plan = collapse([u.description for u in units], [u.body for u in units])
    seconds["copies"] = time.perf_counter() - started
    started = time.perf_counter()
    rep_ids = plan.representatives()
    representatives = [units[i] for i in rep_ids]
    matrix, terms = tfidf([u.description for u in representatives])
    cosines = top_k_pairs(matrix, top_k, cosine_min, mutual=mutual)
    seconds["blocking"] = time.perf_counter() - started
    started = time.perf_counter()
    triggers = drop_boilerplate_triggers([_trigger_words(u.description) for u in representatives])
    edges = _accepted_edges(representatives, cosines, triggers, same_domain=same_domain, trigger_min=trigger_min,
                            cosine_strong=cosine_strong)
    clusters = _clusters(units, edges, rep_ids, plan, matrix, terms, link_min)
    original_edges = tuple(Edge(rep_ids[e.a], rep_ids[e.b], e.cosine, e.trigger_jaccard, e.shared_triggers)
                           for e in edges)
    seconds["filter_and_cluster"] = time.perf_counter() - started
    params = {"top_k": top_k, "same_domain": same_domain, "cosine_min": cosine_min, "trigger_min": trigger_min,
              "cosine_strong": cosine_strong, "mutual": mutual, "link_min": link_min,
              "trigger_max_df": TRIGGER_MAX_DF}
    return SimilarResult(units=units, plan=plan, edges=original_edges, clusters=clusters, params=params,
                         seconds={k: round(v, 3) for k, v in seconds.items()})
