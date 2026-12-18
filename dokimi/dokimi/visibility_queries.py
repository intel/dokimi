# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Derive a family plan and independent reference from annotated user requests."""

import hashlib
import json
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Literal


@dataclass(frozen=True)
class Intent:
    family: str
    capability: str
    applicability: Literal['supported', 'unsupported']
    constraints: tuple[str, ...]


_FIELDS = {'id', 'query', 'intent_id', 'family', 'capability', 'applicability', 'constraints'}


def _normalize(query: str) -> str:
    return ' '.join(unicodedata.normalize('NFKC', query).casefold().split())


def _parse_line(line: str) -> tuple[str, str, str, Intent]:
    row = json.loads(line)
    if not isinstance(row, dict) or row.keys() != _FIELDS:
        raise ValueError('Expected an object with id, query, intent_id, family, capability, applicability and constraints')
    for field in _FIELDS - {'constraints'}:
        if not isinstance(row[field], str) or not row[field].strip():
            raise ValueError(f'{field} must be a nonempty string')
        row[field] = row[field].strip()
    applicability = row['applicability']
    if applicability not in {'supported', 'unsupported'}:
        raise ValueError('applicability must be supported or unsupported')
    constraints = row['constraints']
    if not isinstance(constraints, list) or any(not isinstance(s, str) or not s.strip() for s in constraints):
        raise ValueError('constraints must be an array of nonempty strings')
    intent = Intent(row['family'], row['capability'], applicability,
                    tuple(sorted({item.strip() for item in constraints})))
    return row['id'], row['query'], row['intent_id'], intent


def _group_requests(raw: bytes) -> tuple[dict[str, Intent], dict[str, dict[str, str]]]:
    intents: dict[str, Intent] = {}
    requests: dict[str, dict[str, str]] = defaultdict(dict)
    seen_ids: set[str] = set()
    query_intents: dict[str, str] = {}
    family_names: dict[str, str] = {}
    for number, line in enumerate(raw.decode('utf-8-sig').split('\n'), start=1):
        if not line.strip():
            continue
        try:
            request_id, query, intent_id, intent = _parse_line(line)
            if request_id in seen_ids:
                raise ValueError('Duplicate request ID')
            if intents.setdefault(intent_id, intent) != intent:
                raise ValueError('Rows with the same intent ID must have consistent annotations')
            if query_intents.setdefault(_normalize(query), intent_id) != intent_id:
                raise ValueError('Identical normalized requests must use the same intent ID')
            if family_names.setdefault(intent.family.casefold(), intent.family) != intent.family:
                raise ValueError('Use consistent capitalization for family labels')
            seen_ids.add(request_id)
            requests[intent_id][request_id] = query
        except ValueError as exc:
            raise ValueError(f'Request line {number}: {exc}') from exc
    return intents, requests


def _order(ids: list[str]) -> list[str]:
    return sorted(ids, key=lambda key: (hashlib.sha256(key.encode('utf-8', errors='surrogatepass')).digest(), key))


def prepare_queries(raw: bytes, product: str, source: str, holdout_percent: int) -> tuple[dict[str, Any], dict[str, Any]]:
    product, source = product.strip(), source.strip()
    if not product or not source:
        raise ValueError('Product and source are required')
    if not 1 <= holdout_percent <= 99:
        raise ValueError('--holdout-percent must be between 1 and 99')
    intents, requests = _group_requests(raw)
    supported = _order([key for key, intent in intents.items() if intent.applicability == 'supported'])
    unsupported = _order([key for key, intent in intents.items() if intent.applicability == 'unsupported'])
    if len(supported) < 2:
        raise ValueError('At least two distinct supported intents are required')
    n_supported = min(len(supported) - 1, max(1, len(supported) * holdout_percent // 100))
    n_unsupported = max(1, len(unsupported) * holdout_percent // 100)
    held_out = sorted(supported[:n_supported] + unsupported[:n_unsupported])

    family_counts = Counter[str]()
    for key in supported[n_supported:]:
        family_counts[intents[key].family] += len(requests[key])
    families = [{'name': name, 'requests': count}
                for name, count in sorted(family_counts.items(), key=lambda pair: (-pair[1], pair[0]))]
    digest = hashlib.sha256(raw).hexdigest()
    plan = dict(product=product, source=source, dataset_sha256=digest, holdout_percent=holdout_percent,
                families=families)
    reference = dict(product=product, reference=source, dataset_sha256=digest, holdout_percent=holdout_percent,
                     intents=[_reference_intent(key, intents[key], requests[key]) for key in held_out])
    return plan, reference


def _reference_intent(key: str, intent: Intent, requests: dict[str, str]) -> dict[str, Any]:
    return dict(id=key, problem=requests[min(requests)], family=intent.family, capability=intent.capability,
                constraints=list(intent.constraints), applicability=intent.applicability, weight=len(requests))
