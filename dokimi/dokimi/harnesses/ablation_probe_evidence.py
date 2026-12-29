# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Link a frozen probe label matrix to the exact bytes removed from a skill."""

from collections import Counter, defaultdict
from collections.abc import Iterable
from math import comb, prod
from typing import Any

from dokimi.artifacts import ArtifactValidationError, validate_artifact
from dokimi.digest import bytes_hex
from dokimi.files import InputError, read_json_input_bytes

_LABEL_AXES = ("probes", "repeats", "judges")
_Coordinates = tuple[str, str, str]


def read_probe_evidence(path: str, *, claim_id: str, model: str) -> dict[str, Any]:
    """Read the frozen evidence once and document any missing grades as missing."""
    raw, evidence = read_json_input_bytes(path, flag="--probe-evidence")
    if not isinstance(evidence, dict):
        raise InputError(f"--probe-evidence {path}: expected a JSON object")
    try:
        validate_artifact("claim_probe_evidence", evidence)
    except ArtifactValidationError as exc:
        raise InputError(f"--probe-evidence {path}: {exc}") from exc
    if evidence["claim_id"] != claim_id or evidence["model"] != model:
        raise InputError(f"--probe-evidence {path}: claim_id and model must match --claim-id and --model")
    labels = _scored_labels(evidence)
    sizes = [len(evidence[axis]) for axis in _LABEL_AXES]
    return {
        "sha256": bytes_hex(raw), "artifact": evidence,
        "category": _category(labels.values(), planned=prod(sizes)),
        "agreement": {axis: _agreement(labels, position, sizes) for position, axis in enumerate(_LABEL_AXES)},
    }


def _scored_labels(evidence: dict[str, Any]) -> dict[_Coordinates, str]:
    repeats, judges = set(evidence["repeats"]), set(evidence["judges"])
    labels = {}
    for probe, rated in evidence["probes"].items():
        if extra := sorted(rated.keys() - repeats):
            raise InputError(f"--probe-evidence: probe {probe!r} uses undeclared repeats {extra}")
        for repeat, grades in rated.items():
            if extra := sorted(grades.keys() - judges):
                raise InputError(f"--probe-evidence: probe {probe!r}, repeat {repeat!r} uses undeclared judges {extra}")
            labels.update({(probe, repeat, judge): grade for judge, grade in grades.items() if grade is not None})
    return labels


def _category(labels: Iterable[str], *, planned: int) -> str:
    counts = Counter(labels)
    if len(counts) > 1:
        return "mixed"
    return next(iter(counts)) if counts.total() == planned else "unmeasured"


def _agreement(labels: dict[_Coordinates, str], position: int, sizes: list[int]) -> dict[str, int]:
    """Vary one axis with the other two fixed so the agreements stay distinct."""
    groups: defaultdict[tuple[str, ...], Counter[str]] = defaultdict(Counter)
    for coordinate, label in labels.items():
        groups[coordinate[:position] + coordinate[position + 1:]][label] += 1
    same = sum(comb(n, 2) for counts in groups.values() for n in counts.values())
    scored = sum(comb(counts.total(), 2) for counts in groups.values())
    planned = comb(sizes[position], 2) * prod(sizes[:position] + sizes[position + 1:])
    return {"same": same, "scored": scored, "planned": planned}
