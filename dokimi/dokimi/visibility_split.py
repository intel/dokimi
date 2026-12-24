# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Freeze and replay the development/reference partition for annotated requests."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from dokimi.digest import json_hex
from dokimi.visibility_queries import Intent, _group_requests, _split_intents, query_artifacts

VERSION = 'visibility_split_manifest.v1'
ALGORITHM = 'sha256-intent-strata/v1'


def _split_config(requested: dict[str, Any], prior: dict[str, Any] | None,
                  lineage: str | None) -> dict[str, Any]:
    if prior is None:
        percent = requested['holdout_percent']
        return {**requested, 'holdout_percent': 30 if percent is None else percent,
                'split_by_family': bool(requested['split_by_family']), 'fixed_weights': bool(requested['fixed_weights'])}
    config = prior['split']
    if (prior['algorithm'] != ALGORITHM or (lineage is not None and lineage != prior['lineage'])
            or any(value is not None and value != config[key] for key, value in requested.items())):
        raise ValueError('Split, corpus, market or weight policy changed. Start a new lineage.')
    return config


def _event_digests(key: str, annotation: str, observations: dict[str, str],
                   old_events: dict[str, str]) -> dict[str, str]:
    events = {event_id: json_hex([key, annotation, text]) for event_id, text in observations.items()}
    if any(old_events.get(event_id, digest) != digest for event_id, digest in events.items()):
        raise ValueError('An existing request ID changed content or annotation. Start a new lineage.')
    return events


def _record_intents(intents: dict[str, Intent], requests: dict[str, dict[str, str]], config: dict[str, Any],
                    old_entries: dict[str, Any], old_events: dict[str, str], *, initial: bool,
                    new_intents: str) -> tuple[dict[str, Any], dict[str, str]]:
    starting_holdout = (_split_intents(intents, config['holdout_percent'], by_family=config['split_by_family'])
                        if initial else set())
    entries = {key: {**row, 'current_weight': 0, 'missing': True} for key, row in old_entries.items()}
    events: dict[str, str] = {}
    for key, intent in sorted(intents.items()):
        annotation = json_hex(asdict(intent))
        observations = requests[key]
        weight = len(observations)
        events.update(_event_digests(key, annotation, observations, old_events))
        old = old_entries.get(key)
        if old is None:
            if not initial and new_intents == 'reject':
                raise ValueError(f'New intent {key!r} is not in the manifest; --new-intents reject refuses it')
            partition = ('reference' if key in starting_holdout else 'development') if initial else new_intents
            old = {'annotation_sha256': annotation, 'applicability': intent.applicability,
                   'partition': partition, 'original_weight': weight,
                   'problem': observations[min(observations)] if partition == 'reference' else None}
        elif old['annotation_sha256'] != annotation:
            raise ValueError('Intent annotation changed. Review it and start a new lineage.')
        entries[key] = {**old, 'current_weight': weight, 'missing': False}
    return entries, events


def frozen_split(raw: bytes, product: str, source: str, *, holdout_percent: int | None = None,
                 split_by_family: bool | None = None, market: str | None = None, lineage: str | None = None,
                 prior: dict[str, Any] | None = None, new_intents: str = 'quarantine',
                 fixed_weights: bool | None = None) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any]]:
    product, source = product.strip(), source.strip()
    market, lineage = (None if value is None else value.strip() for value in (market, lineage))
    if not product or not source or market == '' or lineage == '':
        raise ValueError('Product, source and any market or lineage must be nonempty')
    if new_intents not in ('quarantine', 'development', 'reject'):
        raise ValueError('Unknown new-intent policy')
    requested = {'product': product, 'source': source, 'market': market, 'holdout_percent': holdout_percent,
                 'split_by_family': split_by_family, 'fixed_weights': fixed_weights}
    config = _split_config(requested, prior, lineage)
    percent = config['holdout_percent']
    if not 1 <= percent <= 99:
        raise ValueError('--holdout-percent must be between 1 and 99')
    old_entries = prior['intents'] if prior is not None else {}
    frozen_problems = ((key, row['problem']) for key, row in old_entries.items() if row['partition'] == 'reference')
    intents, requests = _group_requests(raw, frozen_problems=frozen_problems)
    if prior is None and not intents:
        raise ValueError('At least one annotated request is required')

    old_events = prior['events'] if prior is not None else {}
    entries, events = _record_intents(intents, requests, config, old_entries, old_events, initial=prior is None,
                                      new_intents=new_intents)

    heldout = {key for key, row in entries.items() if row['partition'] == 'reference' and not row['missing']}
    quarantine = {key for key, row in entries.items() if row['partition'] == 'quarantine'}
    plan, reference = query_artifacts(raw, product, source, percent, intents, requests, heldout, quarantine,
                                      split_by_family=config['split_by_family'])
    for intent_row in reference['intents']:
        entry = entries[intent_row['id']]
        intent_row['problem'] = entry['problem']
        if config['fixed_weights']:
            intent_row['weight'] = entry['original_weight']
    reference_entries = [row for row in entries.values() if row['partition'] == 'reference']
    membership_comparable = not any(row['missing'] for row in reference_entries)
    weights_comparable = config['fixed_weights'] or all(
        row['original_weight'] == row['current_weight'] for row in reference_entries)
    semantic = json_hex(events)
    manifest = {
        'schema_version': VERSION, 'algorithm': ALGORITHM,
        'lineage': prior['lineage'] if prior is not None else lineage or json_hex([config, semantic]),
        'revision': 1 if prior is None else prior['revision'] + 1,
        'parent_manifest_sha256': None if prior is None else json_hex(prior),
        'dataset_sha256': plan['dataset_sha256'], 'semantic_sha256': semantic, 'split': config,
        'intents': entries, 'events': {**old_events, **events},
        'reference_comparable': membership_comparable,
        'weighted_comparable': membership_comparable and weights_comparable,
    }
    return plan, reference if any(intents[key].applicability == 'supported' for key in heldout) else None, manifest
