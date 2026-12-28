# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Validate external visibility decisions and compute coverage without I/O."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable
from typing import Any

from dokimi.digest import bytes_hex

RUBRIC = 'goal-constraints/v1'
EXTERNAL_POLICY = 'external-confirmed/v1'
QUESTIONS_VERSION = 'visibility_questions.v1'
DECISION_VERSION = 'visibility_decision.v1'
SCORE_VERSION = 'visibility_score.v1'
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}')
_SHA256 = re.compile(r'[0-9a-f]{64}')
_REFERENCE_METADATA = {
    'run_id', 'dokimi_version', 'dokimi_commit', 'dataset_sha256',
    'holdout_percent', 'actual_holdout_percent', 'split_by_family',
}


def canonical_json(value: Any) -> bytes:
    """The UTF-8 encoding used for visibility fingerprints."""
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(',', ':')).encode('utf-8', errors='strict')


def fingerprint(value: Any) -> str:
    return bytes_hex(canonical_json(value))


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_id(value: Any) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _index(rows: Any, what: str, *, strict_ids: bool = True) -> dict[str, dict[str, Any]]:
    if not isinstance(rows, list):
        raise ValueError(f'Expected a list of {what}')
    indexed: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = row.get('id') if isinstance(row, dict) else None
        if not isinstance(key, str) or not (_valid_id(key) if strict_ids else _text(key)):
            raise ValueError(f'Invalid {what} ID')
        if key in indexed:
            raise ValueError(f'Duplicate {what} ID')
        indexed[key] = row
    return indexed


def question_inputs(bundle: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Validate the shared question input, including cross-references."""
    if (not isinstance(bundle, dict) or bundle.get('schema_version') != QUESTIONS_VERSION
            or not _text(bundle.get('product')) or not _text(bundle.get('locale'))):
        raise ValueError('Invalid question artifact, product or locale')
    questions = _index(bundle.get('questions'), 'question')
    evidence = _index(bundle.get('evidence', []), 'evidence')
    if not questions:
        raise ValueError('At least one question is required')
    if any(not _text(item.get('text')) for item in evidence.values()):
        raise ValueError('Evidence must have text')
    for question in questions.values():
        refs = question.get('evidence_ids', [])
        if (not _text(question.get('text')) or
                ('negative_control' in question and not _text(question['negative_control']))):
            raise ValueError('Question and any supplied control must have text')
        if not isinstance(refs, list) or any(not _valid_id(key) or key not in evidence for key in refs):
            raise ValueError('Question cites unknown or invalid evidence')
        if len(set(refs)) != len(refs):
            raise ValueError('Question cites duplicate evidence')
    return questions, evidence


def reference_weights(reference: dict[str, Any], product: str) -> tuple[dict[str, dict[str, Any]], dict[str, float]]:
    """Index the reference and validate its denominator, including unsupported rows."""
    if (not isinstance(reference, dict) or reference.get('schema_version') != 'visibility_intents.v1'
            or reference.get('product') != product or not _text(reference.get('reference'))):
        raise ValueError('Invalid reference artifact or inconsistent product')
    intents = _index(reference.get('intents'), 'intent', strict_ids=False)
    weights: dict[str, float] = {}
    for key, intent in intents.items():
        weight = intent.get('weight', 1)
        applicability = intent.get('applicability')
        constraints = intent.get('constraints')
        if (not _text(intent.get('problem')) or not isinstance(constraints, list)
                or any(not _text(item) for item in constraints)):
            raise ValueError('Invalid reference problem or constraints')
        if applicability not in ('supported', 'unsupported'):
            raise ValueError('Invalid intent applicability')
        try:
            valid_weight = type(weight) in (int, float) and math.isfinite(weight) and weight > 0
        except OverflowError:
            valid_weight = False
        if not valid_weight:
            raise ValueError('Intent weights must be positive and finite')
        if applicability == 'supported':
            weights[key] = weight
    try:
        valid_total = math.isfinite(sum(weights.values()))
    except OverflowError:
        valid_total = False
    if not weights or not valid_total:
        raise ValueError('The reference needs a finite nonzero supported denominator')
    return intents, weights


def _bindings(bundle: dict[str, Any], reference: dict[str, Any], questions: dict[str, dict[str, Any]],
              evidence: dict[str, dict[str, Any]]) -> dict[str, dict[str, str]]:
    reference_data = {key: value for key, value in reference.items() if key not in _REFERENCE_METADATA}
    reference_data['intents'] = sorted(reference['intents'], key=lambda intent: intent['id'])
    reference_hash = fingerprint(reference_data)
    return {
        key: {
            'schema_version': DECISION_VERSION, 'question_id': key, 'rubric': RUBRIC,
            'question_sha256': fingerprint({
                'schema_version': bundle['schema_version'], 'product': bundle['product'],
                'locale': bundle['locale'], 'rubric': RUBRIC, 'question': question,
            }),
            'evidence_sha256': fingerprint([evidence[ref] for ref in sorted(question.get('evidence_ids', []))]),
            'reference_sha256': reference_hash,
        }
        for key, question in questions.items()
    }


def decision_bindings(questions: dict[str, Any], reference: dict[str, Any]) -> list[dict[str, str]]:
    """Return one unsigned review template per question, with all digests filled."""
    indexed, evidence = question_inputs(questions)
    reference_weights(reference, questions['product'])
    return list(_bindings(questions, reference, indexed, evidence).values())


def confirmed_intents(weights: dict[str, float], decisions: Iterable[dict[str, Any]]) -> set[str]:
    return weights.keys() & {row['intent_id'] for row in decisions
                             if row['status'] == 'matched' and row.get('eligible', True)}


def coverage_totals(weights: dict[str, float], covered: set[str]) -> dict[str, Any]:
    """Shared arithmetic for confirmed matches, under the caller's eligibility policy."""
    covered_weight = sum(weights[key] for key in sorted(covered))
    total_weight = sum(weights[key] for key in sorted(weights))
    return {
        'supported': len(weights), 'covered': len(covered), 'covered_weight': covered_weight,
        'total_weight': total_weight, 'coverage': len(covered) / len(weights),
        'weighted_coverage': covered_weight / total_weight,
    }


def _validate_reviewer(row: dict[str, Any]) -> None:
    reviewer = row['reviewer']
    if (not isinstance(reviewer, dict) or reviewer.keys() != {'kind', 'id'}
            or reviewer['kind'] not in ('human', 'model') or not _text(reviewer['id'])):
        raise ValueError('Invalid decision reviewer')
    if 'supersedes_sha256' in row and (
        reviewer['kind'] != 'human' or not isinstance(row['supersedes_sha256'], str)
        or not _SHA256.fullmatch(row['supersedes_sha256'])
    ):
        raise ValueError('Invalid human override provenance')
    if 'reason' in row and not _text(row['reason']):
        raise ValueError('Invalid decision explanation')


def _validate_decision(row: dict[str, Any], bindings: dict[str, dict[str, str]],
                       intents: dict[str, dict[str, Any]]) -> str:
    key = row.get('question_id') if isinstance(row, dict) else None
    if not _valid_id(key) or key not in bindings:
        raise ValueError('Decision names an unknown or invalid question')
    binding = bindings[key]
    if any(row.get(field) != value for field, value in binding.items()):
        raise ValueError('Decision has stale fingerprints, schema or rubric')
    required = binding.keys() | {'reviewer', 'status', 'intent_id'}
    if not required <= row.keys() <= required | {'supersedes_sha256', 'reason', 'eligible'}:
        raise ValueError('Invalid decision fields')
    _validate_reviewer(row)
    status, intent = row['status'], row['intent_id']
    if status not in ('matched', 'no_match', 'disputed', 'error'):
        raise ValueError('Invalid decision status')
    if 'eligible' in row and (status != 'matched' or type(row['eligible']) is not bool):
        raise ValueError('Eligibility is a boolean for matched decisions')
    if status == 'matched':
        if not isinstance(intent, str) or intent not in intents:
            raise ValueError('Matched decision names an unknown intent')
    elif intent is not None:
        raise ValueError('Only a matched decision may name an intent')
    return key


def score_visibility(questions: dict[str, Any], reference: dict[str, Any], decisions: Iterable[dict[str, Any]],
                     policy: str = EXTERNAL_POLICY, *, audit: bool = False) -> dict[str, Any]:
    """Score final decisions. Missing rows, disputes and errors remain distinct."""
    if policy != EXTERNAL_POLICY:
        raise ValueError('Unknown visibility scoring policy')
    indexed, evidence = question_inputs(questions)
    intents, weights = reference_weights(reference, questions['product'])
    bindings = _bindings(questions, reference, indexed, evidence)
    by_question: dict[str, dict[str, Any]] = {}
    for row in decisions:
        key = _validate_decision(row, bindings, intents)
        if key in by_question:
            raise ValueError('Duplicate final decision for a question')
        by_question[key] = row

    matched = [row for row in by_question.values() if row['status'] == 'matched']
    covered = confirmed_intents(weights, matched)
    totals = coverage_totals(weights, covered)
    missing = len(indexed) - len(by_question)
    errors = sum(row['status'] == 'error' for row in by_question.values())
    disputed = sum(row['status'] == 'disputed' for row in by_question.values())
    incomplete = bool(missing or errors or disputed)
    result = {
        'schema_version': SCORE_VERSION, 'policy': policy, 'status': 'incomplete' if incomplete else 'complete',
        **totals, 'reviewed': len(by_question) - errors, 'missing': missing, 'errors': errors,
        'disputed': disputed, 'unsupported_matches': sum(row['intent_id'] not in weights for row in matched),
        'ineligible_matches': sum(row.get('eligible') is False for row in matched),
        'unmapped': sum(row['status'] == 'no_match' for row in by_question.values()), 'model_calls': 0,
        'coverage': None if incomplete else totals['coverage'],
        'weighted_coverage': None if incomplete else totals['weighted_coverage'],
        'coverage_lower_bound': totals['coverage'] if disputed and not (missing or errors) else None,
        'weighted_coverage_lower_bound': totals['weighted_coverage'] if disputed and not (missing or errors) else None,
    }
    if audit:
        result['audit'] = {
            'questions': questions, 'reference': reference,
            'decisions': [by_question[key] for key in sorted(by_question)],
            'covered_intents': sorted(covered),
            'missing_intents': None if incomplete else sorted(weights.keys() - covered),
            'missing_questions': sorted(indexed.keys() - by_question.keys()),
        }
    return result
