# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import copy
import json
import os
import socket
import stat
import sys
from pathlib import Path

import pytest

from dokimi import atomic_write, llm
from dokimi.cli import main
from dokimi.commands import visibility, visibility_review_run
from dokimi.visibility_review import review_scenarios, scenario_decisions
from dokimi.visibility_score import canonical_json, decision_bindings, fingerprint, score_visibility


SECRET = 'PRIVATE-content-9db154'
FIXTURES = Path(__file__).parent / 'fixtures' / 'artifacts'


@pytest.fixture
def inputs():
    questions = {
        'schema_version': 'visibility_questions.v1', 'locale': 'en-US', 'product': 'demo',
        'questions': [{'id': f'q{n}', 'text': f'Question {n} {SECRET}', 'evidence_ids': ['e1']} for n in range(3)],
        'evidence': [{'id': 'e1', 'text': SECRET, 'version': '2026-12-23'}],
    }
    reference = {
        'schema_version': 'visibility_intents.v1', 'product': 'demo', 'reference': SECRET,
        'intents': [dict(id=key, weight=weight, applicability=applicability, problem=f'Need {key}',
                         constraints=['today'])
                    for key, weight, applicability in (
                        ('i2', 2, 'supported'), ('i5', 1, 'supported'), ('i6', 1, 'supported'),
                        ('i10', 1, 'unsupported'))],
    }
    return questions, reference


def decisions_for(inputs, intent_ids=('i2', 'i2', 'i5')):
    return [{**binding, 'reviewer': {'kind': 'human', 'id': SECRET}, 'reason': SECRET,
             'status': 'matched' if intent else 'no_match', 'intent_id': intent}
            for binding, intent in zip(decision_bindings(*inputs), intent_ids, strict=True)]


def write_json(path, value):
    path.write_text(json.dumps(value), encoding='utf-8')
    return path


def invoke(monkeypatch, *args):
    monkeypatch.setattr(sys, 'argv', ['dokimi', 'visibility', *map(str, args)])
    try:
        main()
    except SystemExit as exc:
        return exc.code
    return 0


def no_provider(*_args, **_kwargs):
    pytest.fail('The free reducer must not create a provider or connection')


def test_canonical_vector_and_reference_identity(inputs):
    value = json.loads(' { "z" : "café ☕", "a" : " x " } ')
    assert canonical_json(value) == '{"a":" x ","z":"café ☕"}'.encode()
    assert fingerprint(value) == 'acc08a147acd19da14f778243c1d0d99bfe40ed26c4b7ed234f2c37585bf366e'
    assert fingerprint(value) == fingerprint({'a': ' x ', 'z': 'café ☕'})
    questions, reference = inputs
    reordered = dict(reference, intents=list(reversed(reference['intents'])), dataset_sha256='0' * 64,
                     run_id='later', actual_holdout_percent=42.0)
    assert decision_bindings(questions, reference) == decision_bindings(questions, reordered)


def test_arithmetic_and_audit(inputs):
    rows = decisions_for(inputs)
    result = score_visibility(*inputs, rows)
    assert (result['coverage'], result['weighted_coverage'], result['model_calls']) == (2 / 3, .75, 0)
    assert (result['covered'], result['reviewed'], result['covered_weight'], result['total_weight']) == (2, 3, 3, 4)
    assert SECRET not in json.dumps(result)
    assert score_visibility(*inputs, reversed(rows), audit=True)['audit']['missing_intents'] == ['i6']
    rows[0].update(eligible=False)
    rows[1].update(intent_id='i10')
    rows[2].update(status='no_match', intent_id=None)
    result = score_visibility(*inputs, rows)
    assert (result['covered'], result['unsupported_matches'], result['unmapped']) == (0, 1, 1)


@pytest.mark.parametrize('change', ['question', 'evidence', 'locale', 'weight', 'product', 'malformed_id',
                                    'duplicate_question', 'invalid_evidence'])
def test_invalid_replay_questions(inputs, change):
    questions, reference = copy.deepcopy(inputs)
    rows = decisions_for(inputs)
    if change == 'question':
        questions['questions'][0]['text'] += ' '
    elif change == 'evidence':
        questions['evidence'][0]['version'] = 'changed'
    elif change == 'locale':
        questions['locale'] = 'es'
    elif change == 'weight':
        reference['intents'][0]['weight'] += 1
    elif change == 'product':
        reference['product'] = 'wrong'
    elif change == 'malformed_id':
        questions['questions'][0]['id'] = 'bad id\n'
    elif change == 'duplicate_question':
        questions['questions'][1]['id'] = 'q0'
    else:
        questions['questions'][0]['evidence_ids'] = ['missing']
    with pytest.raises(ValueError, match='Invalid|unknown|Duplicate|stale'):
        score_visibility(questions, reference, rows)


@pytest.mark.parametrize('change', ['duplicate_intent', 'empty_reference', 'invalid_weight', 'unknown_intent',
                                    'extra_question', 'duplicate_decision', 'invalid_status', 'bad_reviewer',
                                    'invalid_override'])
def test_invalid_replay_reference_or_decision(inputs, change):
    questions, reference = copy.deepcopy(inputs)
    rows = decisions_for(inputs)
    if change == 'duplicate_intent':
        reference['intents'].append(reference['intents'][0])
    elif change == 'empty_reference':
        reference['intents'] = [reference['intents'][-1]]
    elif change == 'invalid_weight':
        reference['intents'][-1]['weight'] = float('inf')
    elif change == 'unknown_intent':
        rows[0]['intent_id'] = 'bad'
    elif change == 'extra_question':
        rows[0]['question_id'] = 'bad'
    elif change == 'duplicate_decision':
        rows.append(rows[0])
    elif change == 'invalid_status':
        rows[0]['status'] = 'no_match'
    elif change == 'bad_reviewer':
        rows[0]['reviewer'] = {'kind': 'bot', 'id': 'id'}
    else:
        rows[0]['supersedes_sha256'] = 'invalid'
    with pytest.raises(ValueError, match='Invalid|Unknown|unknown|Duplicate|positive|stale|finite|Only'):
        score_visibility(questions, reference, rows)


@pytest.mark.parametrize('status', ['disputed', 'error', 'missing'])
def test_incomplete_replay(inputs, status):
    rows = decisions_for(inputs)
    if status == 'missing':
        rows.pop()
    else:
        rows[-1] = {**rows[-1], 'status': status, 'intent_id': None}
    result = score_visibility(*inputs, rows, audit=True)
    assert result['status'] == 'incomplete'
    assert result['coverage'] is result['weighted_coverage'] is result['audit']['missing_intents'] is None
    assert result['coverage_lower_bound'] == (1 / 3 if status == 'disputed' else None)
    assert result['weighted_coverage_lower_bound'] == (.5 if status == 'disputed' else None)


@pytest.mark.parametrize('status', ['missing', 'error'])
def test_dispute_has_no_lower_bound_with_missing_or_errored_rows(inputs, status):
    rows = decisions_for(inputs)
    rows[0].update(status='disputed', intent_id=None)
    if status == 'missing':
        rows.pop()
    else:
        rows[-1].update(status='error', intent_id=None)
    report = score_visibility(*inputs, rows)
    assert report['coverage_lower_bound'] is report['weighted_coverage_lower_bound'] is None


def test_cli_replay_is_provider_free_on_complete_partial_and_invalid(inputs, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(llm, 'LLM', no_provider)
    monkeypatch.setattr(llm, 'Invoker', no_provider)
    monkeypatch.setattr(visibility_review_run, 'LLM', no_provider)
    monkeypatch.setattr(visibility, 'get_llm', no_provider)
    monkeypatch.setattr(socket.socket, 'connect', no_provider)
    questions, reference = [write_json(tmp_path / f'{SECRET}-{i}.json', data) for i, data in enumerate(inputs)]
    answers, sheet, output = [tmp_path / f'{SECRET}-{name}' for name in ('decisions', 'sheet', 'output')]
    flags = ['--questions', questions, '--intents', reference]
    assert invoke(monkeypatch, 'review-sheet', *flags, '--out', sheet, '--json') == 0
    assert [json.loads(line) for line in sheet.read_text().splitlines()] == decision_bindings(*inputs)
    argv = ['score', *flags, '--decisions', answers, '--summary-only', '--out', output, '--json']
    rows = decisions_for(inputs)
    for valid_rows, exit_code, weighted in ((rows, 0, .75), (rows[:1], 3, None), ([], 3, None)):
        answers.write_text('\n'.join(map(json.dumps, valid_rows)), encoding='utf-8')
        assert invoke(monkeypatch, *argv) == exit_code
        assert json.loads(output.read_text())['weighted_coverage'] == weighted
        captured = capsys.readouterr()
        assert SECRET not in captured.out + captured.err + output.read_text()
    original = output.read_bytes()
    for text, message in ((json.dumps(dict(rows[0], evidence_sha256='0' * 64)), 'stale fingerprints'),
                          (json.dumps(rows[0]) + '\n\n' + json.dumps(dict(rows[1], status=SECRET)), 'line 3')):
        answers.write_text(text, encoding='utf-8')
        assert invoke(monkeypatch, *argv) == 2
        captured = capsys.readouterr()
        assert message in json.loads(captured.out)['error']['message']
        assert SECRET not in captured.out + captured.err
        assert output.read_bytes() == original
    assert list(tmp_path.glob('*.rejected')) == []


@pytest.mark.skipif(os.name == 'nt', reason='Windows files do not expose POSIX mode bits')
def test_restricted_audit_replaces_public_file_privately(inputs, tmp_path, monkeypatch, capsys):
    questions, reference = [write_json(tmp_path / f'input-{i}.json', data) for i, data in enumerate(inputs)]
    answers, output = tmp_path / 'decisions.jsonl', tmp_path / 'audit.json'
    answers.write_text('\n'.join(map(json.dumps, decisions_for(inputs))), encoding='utf-8')
    output.write_text('previous public contents', encoding='utf-8')
    output.chmod(0o644)
    replace = atomic_write.os.replace
    staged_modes = []

    def observe_replace(source, destination):
        if destination == output:
            staged_modes.append(stat.S_IMODE(source.stat().st_mode))
        replace(source, destination)

    monkeypatch.setattr(atomic_write.os, 'replace', observe_replace)
    assert invoke(monkeypatch, 'score', '--questions', questions, '--intents', reference,
                  '--decisions', answers, '--audit', '--out', output, '--json') == 0
    assert staged_modes == [0o600]
    assert stat.S_IMODE(output.stat().st_mode) == 0o600 and SECRET in output.read_text()
    captured = capsys.readouterr()
    assert SECRET not in captured.out + captured.err


def judge_reply(intent='i2', grounding='supported', valid_control=None, realistic=True):
    return json.dumps(dict(intent_id=intent, grounding=grounding, realistic=realistic, valid_control=valid_control,
                           reason=SECRET))


def chat_model(*responses):
    return llm.Invoker(llm.LLM('demo', adapter=llm.FakeAdapter(*responses), max_retries=0))


def question_review_cli(inputs, tmp_path, monkeypatch, adapter, *options, expected=0):
    questions, reference = [write_json(tmp_path / f'input-{i}.json', data) for i, data in enumerate(inputs)]
    out = tmp_path / 'review.json'
    with llm.use_adapter(adapter):
        assert invoke(monkeypatch, 'review-questions', questions, '--intents', reference, '--out', out,
                      '--model', 'openai/first', *options) == expected
    return json.loads(out.read_text())


def test_question_review_separates_no_match_grounding_and_controls(inputs, tmp_path, monkeypatch, capsys):
    questions, reference = inputs
    questions['questions'][0]['negative_control'] = 'Can it be fixed tomorrow?'
    questions['questions'][1]['evidence_ids'] = []
    adapter = llm.FakeAdapter(judge_reply(valid_control=False), judge_reply(grounding='supported'),
                              judge_reply(intent=None))
    output = question_review_cli(inputs, tmp_path, monkeypatch, adapter)
    assert output['control_reviewed'] == 1 and output['control_passed'] == output['usage_reviewed'] == 0
    assert [row['status'] for row in output['decisions']] == ['matched', 'matched', 'no_match']
    assert [row.get('eligible') for row in output['decisions']] == [False, False, None]
    assert output['results'][1]['primary']['grounding'] == 'unknown'
    assert output['summary']['coverage'] == 0 and output['summary']['ineligible_matches'] == 2
    assert 'Ineligible matches excluded from coverage: 2.' in capsys.readouterr().out
    assert score_visibility(questions, reference, output['decisions'])['model_calls'] == 0


def test_question_review_dispute_outage_and_malformed_response(inputs, tmp_path, monkeypatch):
    adapter = llm.FakeAdapter(judge_reply(), judge_reply(intent='i5'), judge_reply(), RuntimeError(SECRET),
                              '{broken', judge_reply())
    output = question_review_cli(inputs, tmp_path, monkeypatch, adapter, '--judge', 'openai/second', expected=1)
    assert [row['status'] for row in output['decisions']] == ['disputed', 'error', 'error']
    assert output['results'][0]['disagreements'] == ['intent_id']
    assert output['results'][0]['secondary']['intent_id'] == 'i5'
    assert output['results'][1]['secondary'] == {'error': 'provider_failure'}
    assert output['results'][2]['primary'] == {'error': 'malformed_verdict'}
    assert output['summary']['coverage'] is None


def test_disputed_question_review_exits_inconclusive_without_provider_failure(inputs, tmp_path, monkeypatch):
    adapter = llm.FakeAdapter(judge_reply(), judge_reply(intent='i5'), *(judge_reply(),) * 4)
    output = question_review_cli(inputs, tmp_path, monkeypatch, adapter, '--judge', 'openai/second', expected=3)
    assert output['summary']['disputed'] == 1 and output['summary']['errors'] == 0


def test_unrealistic_model_match_does_not_count_toward_coverage(inputs, tmp_path, monkeypatch):
    adapter = llm.FakeAdapter(judge_reply(realistic=False), judge_reply(intent=None), judge_reply(intent=None))
    output = question_review_cli(inputs, tmp_path, monkeypatch, adapter)
    assert output['decisions'][0]['eligible'] is False and output['summary']['covered'] == 0


def test_paired_scenario_with_failed_control_is_ineligible():
    row = dict(scenario_id='q0', intent_id='i2', realistic=True, grounded=True, valid_control=False,
               measurable_usage=True, reason='Review the control before counting the match')
    assert scenario_decisions({'results': [row]})[0]['eligible'] is False


def test_paired_scenario_uses_same_coverage_as_replay(inputs):
    questions, reference = inputs
    scenario = json.loads((FIXTURES / 'visibility_scenarios.v1.json').read_text())
    scenario['product'] = reference['product']
    scenario['scenarios'] = [dict(scenario['scenarios'][0], scenario_id=f'q{i}') for i in range(3)]
    replies = [json.dumps(dict(intent_id=intent, realistic=True, grounded=True, valid_control=True,
                               measurable_usage=True, reason='Same conditions')) for intent in ['i2', 'i2', 'i5']]
    report = review_scenarios(scenario, reference, chat_model(*replies))
    decisions = [dict(row, **binding, reviewer={'kind': 'human', 'id': 'independent'})
                 for row, binding in zip(scenario_decisions(report), decision_bindings(*inputs), strict=True)]
    result = score_visibility(*inputs, decisions)
    assert (report['summary']['coverage'], report['summary']['weighted_coverage']) == (
        result['coverage'], result['weighted_coverage'])
