# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Copy collapse for ``catalog similar`` (intel/dokimi#424): exact copies, then near copies.

Exact copies share a SHA-256 of the whitespace-normalised description and body. Near copies (a fork
that edited a few lines) are found by MinHash LSH over word shingles of the body and confirmed by the
exact shingle Jaccard and description word overlap. Short bodies only participate in exact copy detection.
The caller keeps one representative per group.
"""

from __future__ import annotations

import hashlib
import math
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import chain
from typing import Sequence

import numpy as np

from dokimi.external.description_overlap import NEAR_DUPLICATE_JACCARD
from dokimi.external.description_overlap import _jaccard as _description_jaccard
from dokimi.external.description_overlap import _tokens as _description_tokens

NEAR_COPY_JACCARD = 0.8  # exact shingle Jaccard of two bodies that count as one skill
SHINGLE_WORDS = 8  # words per shingle
PERMS = 128  # MinHash permutations
BANDS = 32  # LSH bands; rows per band = PERMS // BANDS
_PRIME = (1 << 31) - 1
_MULT = np.uint64(1000003)


@dataclass(frozen=True)
class CopyPlan:
    """For each unit: the representative it collapses into, and how it differs from that representative.

    ``kind`` is ``original`` (the representative itself), ``exact`` (same normalized description and body),
    or ``near`` (linked to the representative through one or more near-copy pairs).
    """

    rep_of: tuple[int, ...]
    kind: tuple[str, ...]

    def representatives(self) -> list[int]:
        return [i for i, rep in enumerate(self.rep_of) if i == rep]


def exact_key(description: str, body: str) -> str:
    """SHA-256 of the whitespace-normalised description and body: the text a harness shows the model."""
    normalized_description = " ".join(description.split())
    normalized_body = " ".join(body.split())
    text = f"{len(normalized_description)}:{normalized_description}{normalized_body}"
    return hashlib.sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()


def find_root(parent: list[int], i: int) -> int:
    while parent[i] != i:
        parent[i] = parent[parent[i]]
        i = parent[i]
    return i


def _union(parent: list[int], a: int, b: int) -> None:
    ra, rb = find_root(parent, a), find_root(parent, b)
    if ra != rb:
        parent[max(ra, rb)] = min(ra, rb)  # the smaller index stays the representative


def _word_ids(words: Sequence[str], memo: dict[str, int]) -> np.ndarray:
    ids = []
    for word in words:
        value = memo.get(word)
        if value is None:
            value = memo[word] = zlib.crc32(word.encode("utf-8", errors="surrogatepass"))
        ids.append(value)
    return np.asarray(ids, dtype=np.uint64)


def shingle_hashes(body: str, memo: dict[str, int]) -> np.ndarray:
    """Sorted unique 64-bit hashes of the word shingles of *body* (the whole body when it is short)."""
    ids = _word_ids(body.lower().split(), memo)
    if ids.size == 0:
        return np.empty(0, dtype=np.uint64)
    width = max(ids.size - SHINGLE_WORDS + 1, 1)
    span = min(SHINGLE_WORDS, ids.size)
    hashes = np.zeros(width, dtype=np.uint64)
    with np.errstate(over="ignore"):  # uint64 wrap-around is the hash
        for j in range(span):
            hashes = hashes * _MULT + ids[j:j + width]
    return np.unique(hashes)


def minhash_signature(hashes: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """MinHash signature of a shingle-hash set under the ``PERMS`` affine permutations (a, b)."""
    reduced = hashes % np.uint64(_PRIME)
    with np.errstate(over="ignore"):
        phi = (a[None, :] * reduced[:, None] + b[None, :]) % np.uint64(_PRIME)
    return phi.min(axis=0)


def _permutations() -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(20260418)  # fixed seed: the same catalog always collapses the same way
    a = rng.integers(1, _PRIME, size=PERMS, dtype=np.uint64)
    b = rng.integers(0, _PRIME, size=PERMS, dtype=np.uint64)
    return a, b


def _candidate_pairs(signatures: dict[int, np.ndarray]) -> set[tuple[int, int]]:
    """Pairs of units that agree on every row of at least one LSH band."""
    rows = PERMS // BANDS
    buckets: dict[tuple, list[int]] = defaultdict(list)
    for unit, sig in signatures.items():
        for band in range(BANDS):
            buckets[(band, sig[band * rows:(band + 1) * rows].tobytes())].append(unit)
    pairs: set[tuple[int, int]] = set()
    for members in buckets.values():
        for x in range(len(members)):
            for y in range(x + 1, len(members)):
                pairs.add((min(members[x], members[y]), max(members[x], members[y])))
    return pairs


def _jaccard(a: np.ndarray, b: np.ndarray) -> float:
    if a.size == 0 or b.size == 0:
        return 0.0
    common = np.intersect1d(a, b, assume_unique=True).size
    return common / (a.size + b.size - common)


def _description_prefixes(descriptions: set[frozenset[str]]) -> dict[frozenset[str], list[str]]:
    """Order words rarest-first so each qualifying pair shares at least one prefix word."""
    frequency = Counter(word for words in descriptions for word in words)
    return {
        words: sorted(words, key=lambda word: (frequency[word], word))[
            : len(words) - math.ceil(NEAR_DUPLICATE_JACCARD * len(words)) + 1
        ]
        for words in descriptions
    }


def _description_postings(
    group: dict[frozenset[str], int], prefixes: dict[frozenset[str], list[str]]
) -> dict[str, list[tuple[frozenset[str], int]]]:
    postings: dict[str, list[tuple[frozenset[str], int]]] = defaultdict(list)
    for words, i in group.items():
        for word in prefixes[words]:
            postings[word].append((words, i))
    return postings


def _merge_description_pairs(
    parent: list[int], groups: dict[int, dict[frozenset[str], int]], body_pairs: Sequence[tuple[int, int]]
) -> None:
    prefixes = _description_prefixes({words for group in groups.values() for words in group})
    postings = {i: _description_postings(group, prefixes) for i, group in groups.items()}
    for a, b in chain(((i, i) for i in groups), body_pairs):
        for left, i in groups[a].items():
            candidates = {candidate for word in prefixes[left] for candidate in postings[b].get(word, ())}
            for right, j in candidates:
                if a == b and i >= j:
                    continue
                if find_root(parent, i) != find_root(parent, j) and _description_jaccard(left, right) >= NEAR_DUPLICATE_JACCARD:
                    _union(parent, i, j)


def _merge_near_copies(
    parent: list[int], descriptions: Sequence[str], bodies: Sequence[str], candidates: Sequence[int]
) -> None:
    """Connect pairs with both similar bodies and similar descriptions."""
    memo: dict[str, int] = {}
    perm_a, perm_b = _permutations()
    first: dict[bytes, int] = {}
    hashes: dict[int, np.ndarray] = {}
    groups: dict[int, dict[frozenset[str], int]] = defaultdict(dict)
    for i in candidates:
        body = bodies[i]
        if len(body.split(maxsplit=SHINGLE_WORDS - 1)) < SHINGLE_WORDS:
            continue
        shingles = shingle_hashes(body, memo)
        representative = first.setdefault(shingles.tobytes(), i)
        if representative == i:
            hashes[i] = shingles
        description = descriptions[i]
        words = _description_tokens(description) or frozenset({" ".join(description.lower().split())})
        previous = groups[representative].setdefault(words, i)
        _union(parent, i, previous)
    signatures = {i: minhash_signature(h, perm_a, perm_b) for i, h in hashes.items()}
    body_pairs = [
        (i, j) for i, j in _candidate_pairs(signatures)
        if _jaccard(hashes[i], hashes[j]) >= NEAR_COPY_JACCARD
    ]
    _merge_description_pairs(parent, groups, body_pairs)


def collapse(descriptions: Sequence[str], bodies: Sequence[str]) -> CopyPlan:
    """Group the units by exact copy, then by near copy; the smallest index of a group represents it.

    The caller orders the units (shallowest path first), so the representative is the original.
    """
    n = len(bodies)
    parent = list(range(n))
    keys = [exact_key(d, b) for d, b in zip(descriptions, bodies, strict=True)]
    first: dict[str, int] = {}
    for i, key in enumerate(keys):
        if key in first:
            _union(parent, first[key], i)
        else:
            first[key] = i
    originals = sorted(first.values())
    _merge_near_copies(parent, descriptions, bodies, originals)
    rep_of = tuple(find_root(parent, i) for i in range(n))
    return CopyPlan(rep_of=rep_of, kind=tuple(_kind(i, rep_of[i], keys) for i in range(n)))


def _kind(i: int, representative: int, keys: list[str]) -> str:
    if i == representative:
        return "original"
    if keys[i] == keys[representative]:
        return "exact"
    return "near"
