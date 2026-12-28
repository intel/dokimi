# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""File adapters for provider-free visibility scoring."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from dokimi import cli_flags, cli_output
from dokimi.artifacts import stamp, validate_artifact
from dokimi.atomic_write import write_text_atomic
from dokimi.commands._output import check_artifact_output, protect_inputs
from dokimi.exit_codes import EXIT_INCONCLUSIVE
from dokimi.files import InputError, refuse_device
from dokimi.visibility_score import decision_bindings, score_visibility


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    row: dict[str, Any] = {}
    for key, value in pairs:
        if key in row:
            raise ValueError('Duplicate JSON object key')
        row[key] = value
    return row


def _rejected_constant(_name: str) -> None:
    raise ValueError('Non-finite JSON number')


def parse_json(text: str) -> Any:
    return json.loads(text, object_pairs_hook=_unique_object, parse_constant=_rejected_constant)


def _text_input(path: Path) -> str:
    refuse_device(path)
    return path.read_text(encoding='utf-8')


def load_data(kind: str, path: Path, label: str) -> dict[str, Any]:
    try:
        data = parse_json(_text_input(path))
        if not isinstance(data, dict) or 'schema_version' not in data:
            raise ValueError('Expected a versioned JSON object')
        validate_artifact(kind, data)
        return data
    except (OSError, ValueError, RecursionError) as exc:
        raise InputError(f'{label}: unreadable or invalid {kind} artifact') from exc


def _decisions(path: Path) -> list[dict[str, Any]]:
    try:
        lines = _text_input(path).split('\n')
    except (OSError, ValueError) as exc:
        raise InputError('--decisions: unreadable decision JSONL') from exc
    rows = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = parse_json(line)
            if not isinstance(row, dict):
                raise ValueError('Expected a JSON object')
            validate_artifact('visibility_decision', row)
        except (ValueError, RecursionError) as exc:
            raise InputError(f'--decisions: invalid decision JSONL on line {number}') from exc
        rows.append(row)
    return rows


def guard_output(path: Path, inputs: list[Path], *, option: str = '--out') -> None:
    try:
        protect_inputs(path, inputs, 'visibility')
        target = path.resolve()
        peers = (other.resolve() for other in inputs)
        if any(peer in target.parents or target in peer.parents for peer in peers):
            raise ValueError('A visibility file path must not contain another file path')
        check_artifact_output(str(path), keep_parents=False, atomic_only=True)
    except (OSError, ValueError) as exc:
        raise InputError(f'{option}: cannot use output path') from exc


def write_private(path: Path, text: str, *, option: str = '--out') -> None:
    try:
        write_text_atomic(path, text, new_mode=0o600, preserve_existing=False)
    except (OSError, ValueError) as exc:
        raise InputError(f'{option}: cannot write output') from exc


def score(args: argparse.Namespace) -> None:
    guard_output(args.output, [args.questions, args.intents, args.decisions])
    questions = load_data('visibility_questions', args.questions, '--questions')
    reference = load_data('visibility_intents', args.intents, '--intents')
    decisions = _decisions(args.decisions)
    try:
        result = score_visibility(questions, reference, decisions, audit=args.audit)
    except (ValueError, RecursionError, OverflowError) as exc:
        # Direct reducer errors carry fixed messages. Encoding errors may quote input characters.
        detail = str(exc) if type(exc) is ValueError else 'invalid or inconsistent inputs'
        raise InputError(f'Visibility scoring refused: {detail}') from exc
    try:
        payload = stamp('visibility_score', result)
        validate_artifact('visibility_score', payload)
        text = json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2) + '\n'
    except (ValueError, RecursionError, OverflowError) as exc:
        # The reducer's refusals never interpolate records. Validation exceptions can.
        raise InputError('Visibility scoring refused invalid or inconsistent inputs') from exc
    write_private(args.output, text)
    incomplete = result['status'] == 'incomplete'
    if args.json:
        cli_output.emit_leaf(args.cli_kind, {key: value for key, value in payload.items() if key != 'audit'},
                             status='partial' if incomplete else 'complete')
    else:
        print(f"Visibility score {result['status']}. Reviewed {result['reviewed']} questions. Model calls 0.")
    if incomplete:
        raise SystemExit(EXIT_INCONCLUSIVE)


def review_sheet(args: argparse.Namespace) -> None:
    guard_output(args.output, [args.questions, args.intents])
    questions = load_data('visibility_questions', args.questions, '--questions')
    reference = load_data('visibility_intents', args.intents, '--intents')
    try:
        rows = decision_bindings(questions, reference)
    except (ValueError, RecursionError, OverflowError) as exc:
        raise InputError('Visibility review sheet refused invalid or inconsistent inputs') from exc
    write_private(args.output, ''.join(json.dumps(row) + '\n' for row in rows))
    if args.json:
        cli_output.emit_leaf(args.cli_kind, {'templates': len(rows)})
    else:
        print(f'Wrote {len(rows)} unsigned visibility decision templates.')


def register(actions: argparse._SubParsersAction) -> None:
    for name, handler, help_text in (
        ('score', score, 'Score saved decisions without a provider'),
        ('review-sheet', review_sheet, 'Write unsigned decision templates with fingerprints'),
    ):
        parser = actions.add_parser(name, help=help_text)
        parser.add_argument('--questions', required=True, type=Path, help='Standalone question artifact')
        parser.add_argument('--intents', required=True, type=Path, help='Independent reference artifact')
        if name == 'score':
            parser.add_argument('--decisions', required=True, type=Path, help='Final decision records in JSONL')
            output = parser.add_mutually_exclusive_group()
            output.add_argument('--summary-only', action='store_true', help='Write aggregate counts and rates (default)')
            output.add_argument('--audit', action='store_true', help='Include restricted inputs and IDs in the output file')
        cli_flags.add(parser, 'output', '--out', dest='output', required=True, type=Path, help='Output file')
        cli_flags.add(parser, 'output', '--json', action='store_true', help='Print cli_output.v1 on stdout')
        parser.set_defaults(func=handler, emits_cli_output=True, cli_kind=f'visibility {name}')
