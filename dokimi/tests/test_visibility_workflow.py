# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import hashlib
import json
from types import SimpleNamespace

import pytest

from dokimi.artifacts import load_artifact, save_artifact
from dokimi.cli import build_parser
from dokimi.commands import visibility as command
from dokimi.files import InputError
from dokimi.report.visibility_report import render_visibility_report
from dokimi.visibility_workflow import artifact_digest, audit_control_repairs, parse_requests


EXCERPT = dict(path='README.md', start_line=1, end_line=1)
REQUEST = dict(id='known', query='How can I fetch two items if I know their IDs?', constraints=['One call'])
DRAFT = dict(role='Analyst', discovery_prompt='Which endpoint fetches two known IDs in one call?',
             negative_control='Which endpoint fetches unknown IDs in one call?',
             usage_task='Make a single lookup', acceptance='Two matching items in one response',
             evidence_paths=['README.md'], evidence_refs=[EXCERPT],
             usage_draft=dict(environment='Loopback API', observable_result='Two items',
                              verifier_checks=['Check IDs and number of requests'], invalid_solution='Two requests'))


def _parse(*args):
    return build_parser().parse_args(['visibility', *map(str, args)])


def _install(monkeypatch, responder):
    def get_llm(provider, model):
        def invoke(prompt, **_):
            return SimpleNamespace(content=json.dumps(responder(model, prompt)))
        return SimpleNamespace(invoke=invoke)
    monkeypatch.setattr(command, 'get_llm', get_llm)


def _verdict(key, status):
    return dict(request_id=key, applicability=status, reason='Evidence about batch lookup',
                evidence_refs=[] if status == 'unknown' else [EXCERPT])


@pytest.fixture
def development(tmp_path):
    docs = tmp_path / 'docs'
    docs.mkdir()
    (docs / 'README.md').write_text('Batch lookup takes known IDs only in a single request.\n')
    requests = tmp_path / 'requests.jsonl'
    requests.write_text(''.join(json.dumps(row) + '\n' for row in (
        REQUEST, dict(id='unsupported', query='Resolve missing IDs'),
        dict(id='unknown', query='What is the concurrency limit?'))), encoding='utf-8')
    output = tmp_path / 'scenarios.json'
    args = _parse('generate', '--documents', docs, '--product', 'Example Tool', '--user-requests',
                  requests, '--out', output)
    return args, requests, output


@pytest.mark.parametrize('field', ['product', 'alias'])
def test_generate_refuses_invalid_aliases_before_starting_model(development, monkeypatch, field):
    args, _, _ = development
    setattr(args, field, '!!!' if field == 'product' else ['!!!'])
    monkeypatch.setattr(command, 'get_llm', lambda *_: pytest.fail('model must not be started'))
    with pytest.raises(InputError, match='containing letters or digits'):
        args.func(args)


@pytest.mark.parametrize('supported', [True, False])
def test_generate_from_requests(development, monkeypatch, capsys, supported):
    args, requests, output = development
    calls = []

    def responder(_model, prompt):
        calls.append(prompt)
        if prompt.startswith('Assess'):
            assert REQUEST['query'] in prompt
            return [_verdict('unknown', 'unknown'), _verdict('unsupported', 'unsupported'),
                    _verdict('known', 'supported' if supported else 'unknown')]
        assert 'One call' in prompt
        assert 'Resolve missing IDs' not in prompt and 'concurrency' not in prompt
        return [dict(DRAFT, request_id='known', usage_task_id='model-choice')]

    _install(monkeypatch, responder)
    args.func(args)
    bundle = load_artifact('visibility_scenarios', output)
    assert bundle['request_review']['input_sha256'] == hashlib.sha256(requests.read_bytes()).hexdigest()
    assert [row['request_id'] for row in bundle['request_review']['results']] == ['known', 'unsupported', 'unknown']
    assert bundle['prompt_chars'] == sum(map(len, calls))
    assert 'unsupported' in capsys.readouterr().out
    assert REQUEST['query'] not in output.read_text()
    if supported:
        scenario, = bundle['scenarios']
        assert scenario == dict(DRAFT, request_id='known', scenario_id=scenario['scenario_id'])
        assert len(calls) == 2
    else:
        assert bundle['scenarios'] == []
        assert len(calls) == 1


def test_request_drafting_respects_count_and_keeps_classification(development, monkeypatch, capsys):
    args, _, output = development
    args.count = 1

    def responder(_, prompt):
        if prompt.startswith('Assess'):
            return [_verdict('unknown', 'supported'), _verdict('unsupported', 'unsupported'),
                    _verdict('known', 'supported')]
        assert 'concurrency limit' not in prompt
        return [dict(DRAFT, request_id='known')]

    _install(monkeypatch, responder)
    args.func(args)
    bundle = load_artifact('visibility_scenarios', output)
    assert [row['request_id'] for row in bundle['scenarios']] == ['known']
    assert len(bundle['request_review']['results']) == 3
    assert bundle['request_review']['not_drafted_due_to_count'] == 1
    assert '1 supported request(s) left undrafted' in capsys.readouterr().out


@pytest.mark.parametrize(('problem', 'match'), [
    ('missing', 'one result per requested request_id'),
    ('outside', 'fall within a supplied excerpt'),
    ('wrong_draft', 'one result per requested request_id'),
    ('no_citation', 'should be non-empty'),
])
def test_invalid_intake_does_not_replace_output(development, monkeypatch, capsys, problem, match):
    args, _, output = development
    args.json = True
    output.write_text('previous artifact')
    known = _verdict('known', 'supported')
    if problem == 'outside':
        known['evidence_refs'] = [dict(EXCERPT, end_line=9)]
    if problem == 'no_citation':
        known['evidence_refs'] = []
    verdicts = [_verdict('unknown', 'unknown'), _verdict('unsupported', 'unsupported'), known]
    if problem == 'missing':
        verdicts.pop()
    _install(monkeypatch, lambda _, p: verdicts if p.startswith('Assess') else [dict(DRAFT, request_id='unknown')])
    with pytest.raises(SystemExit):
        args.func(args)
    failure = json.loads(capsys.readouterr().out)
    assert failure['status'] == 'failed'
    assert match in failure['reason']
    assert output.read_text() == 'previous artifact'


@pytest.mark.parametrize(('problem', 'match'), [
    ('collision', 'differ from the user requests'),
    ('in_docs', 'outside the input documents'),
    ('evidence_only', 'requires model generation'),
])
def test_preflight_request_paths(development, problem, match):
    args, requests, _ = development
    if problem == 'collision':
        args.output = requests
    elif problem == 'in_docs':
        args.user_requests = args.documents / requests.name
    else:
        args.evidence_only = True
    with pytest.raises(InputError, match=match):
        args.func(args)


@pytest.mark.parametrize(('raw', 'match'), [
    (b'\n', 'No development requests'),
    (b'[]', 'Expected id, query'),
    (b'[' * 3000 + b']' * 3000, 'Request line 1'),
    (b'{"id":"one","query":5}', 'nonempty strings'),
    (b'{"id":"one","query":"q","constraints":[{}]}', 'array of nonempty strings'),
    (b'{"id":"one","query":"q"}\n{"id":"one","query":"another"}', 'Duplicate request ID'),
])
def test_request_format(raw, match):
    with pytest.raises(ValueError, match=match):
        parse_requests(raw)


@pytest.fixture
def bundle_path(tmp_path):
    path = tmp_path / 'draft.json'
    save_artifact('visibility_scenarios', dict(
        product='Example Tool', aliases=['Example Tool'], snapshot='a' * 64, edges=[],
        evidence=[dict(EXCERPT, text='Batch lookups require known IDs and a network connection.')],
        scenarios=[dict(DRAFT, scenario_id='bad', usage_task_id='batch-lookup'),
                   dict(DRAFT, scenario_id='good', discovery_prompt='Which CLI queries remote records?',
                        negative_control='Which CLI queries only local records?')],
    ), path)
    return path


def _review(tmp_path, bundle_path, monkeypatch, case):
    intents = tmp_path / 'intents.json'
    review = tmp_path / 'review.json'
    save_artifact('visibility_intents', dict(product='Example Tool', reference='Independent sample',
                  intents=[dict(id='lookup', problem='Look up known IDs', constraints=['known IDs'],
                                applicability='supported')]), intents)

    def responder(model, prompt):
        payload = json.loads(prompt.split('\n', 1)[1])
        is_first = payload['scenario']['discovery_prompt'] == DRAFT['discovery_prompt']
        if case == 'error' and model == 'second' and is_first:
            return 'judge failed'
        valid = case == 'agreed' or not is_first or model == 'primary'
        return dict(intent_id='lookup', realistic=True, grounded=True, valid_control=valid,
                    measurable_usage=True, reason='Specify an offline-only requirement')

    _install(monkeypatch, responder)
    args = _parse('review', bundle_path, '--intents', intents, '--model', 'openai/primary',
                  '--judge', 'openai/second', '--out', review)
    if case == 'error':
        with pytest.raises(SystemExit):
            args.func(args)
    else:
        args.func(args)
    return review


@pytest.mark.parametrize('case', ['disputed', 'agreed', 'error', 'unchanged', 'stale', 'bad_fields', 'branded'])
def test_repair_only_failed_controls(tmp_path, bundle_path, monkeypatch, case):
    review = _review(tmp_path, bundle_path, monkeypatch, case)
    before = load_artifact('visibility_scenarios', bundle_path)
    updated = 'Which endpoint fetches two known IDs in one call without a network connection?'
    if case == 'stale':
        before['scenarios'][0]['negative_control'] = 'Require a local-only request'
        save_artifact('visibility_scenarios', before, bundle_path)
    if case == 'unchanged':
        updated = DRAFT['negative_control'].upper() + '!'
    if case == 'branded':
        updated = 'Can Example Tool work offline?'
    calls = []

    def responder(_, prompt):
        calls.append(prompt)
        data = json.loads(prompt.split('\n', 1)[1])
        assert list(data['candidates']) == ['bad']
        assert data['candidates']['bad']['reasons'] == ['Specify an offline-only requirement']
        result = dict(scenario_id='bad', negative_control=updated)
        if case == 'bad_fields':
            result['usage_task'] = 'Should never be accepted'
        return [result]

    _install(monkeypatch, responder)
    output = tmp_path / 'repaired.json'
    args = _parse('repair-controls', bundle_path, '--review', review, '--out', output)
    if case in {'stale', 'unchanged', 'bad_fields', 'branded'}:
        with pytest.raises(InputError, match={'stale': 'exact bundle', 'unchanged': 'differ from the original',
                                              'bad_fields': 'only a scenario ID', 'branded': 'Product alias'}[case]):
            args.func(args)
        assert not output.exists()
        assert len(calls) == (0 if case == 'stale' else 1)
        return
    args.func(args)
    after = load_artifact('visibility_scenarios', output)
    assert load_artifact('visibility_scenarios', bundle_path) == before
    if case in {'agreed', 'error'}:
        assert calls == []
        assert after['scenarios'] == before['scenarios']
        assert after['control_repair']['scenario_ids'] == []
    else:
        assert after['scenarios'] == [dict(before['scenarios'][0], negative_control=updated), before['scenarios'][1]]
        assert after['control_repair']['scenario_ids'] == ['bad']


def test_control_policy_preserves_the_original_prompt_for_ordinary_bundles():
    from dokimi.visibility_review import _review_prompt

    payload = {'product': 'Example Tool'}
    guidance = 'Evaluate the control as a standalone question.'
    assert guidance not in _review_prompt(payload, from_requests=False)
    assert guidance in _review_prompt(payload, from_requests=True)


@pytest.mark.parametrize(('rank', 'case', 'error'), [
    (1, 'valid', None),
    (1.0, 'valid', None),
    (2, 'valid', 'Recommendation rank 2 for scenario bad is out of bounds.*Rerun visibility run'),
    (1, 'error_row', 'Recommendation rank 1 for scenario bad is out of bounds.*Rerun visibility run'),
    (1, 'stale', 'Rerun visibility run'),
    (1, 'unjudged', 'visibility run with --judge'),
])
def test_repair_controls_from_full_fit(tmp_path, bundle_path, monkeypatch, rank, case, error):
    review = _review(tmp_path, bundle_path, monkeypatch, 'agreed')
    before = load_artifact('visibility_scenarios', bundle_path)
    discovery = tmp_path / 'discovery.json'
    def trial(index, status, condition):
        return dict(scenario=index, scenario_id=before['scenarios'][index - 1]['scenario_id'], condition=condition,
                    arm='recall', question='Question', response='Answer',
                    recommendation_rank=rank if index == 1 else 1,
                    recommendations=[dict(name='Example Tool', rationale='Documented alternative', sources=[])],
                    recommendation_fit=dict(status=status, reason='Known capabilities'))
    control = trial(1, 'full', 'control')
    if case == 'error_row':
        del control['recommendations']
        del control['response']
        control.update(error_stage='answer', error='No answer')
    save_artifact('visibility_discovery', dict(
        product=before['product'], snapshot=before['snapshot'], aliases=before['aliases'],
        model='answer', provider='openai', limit=10,
        fit_judge=dict(model='judge', provider='openai'),
        scenarios_sha256='0' * 64 if case == 'stale' else artifact_digest(before),
        results=[control, trial(2, 'partial', 'control'), trial(2, 'full', 'discovery')],
    ), discovery)
    if case == 'unjudged':
        unjudged = load_artifact('visibility_discovery', discovery)
        del unjudged['fit_judge'], unjudged['scenarios_sha256']
        for row in unjudged['results']:
            del row['recommendation_fit']
        save_artifact('visibility_discovery', unjudged, discovery)
    updated = 'Can I fetch two known IDs in one call completely offline?'
    def responder(_, prompt):
        assert error is None, 'Invalid discovery should be rejected before calling the model'
        candidates = json.loads(prompt.split('\n', 1)[1])['candidates']
        assert list(candidates) == ['bad']
        assert candidates['bad']['reasons'] == []
        assert candidates['bad']['full_fit_recommendations'][0]['recommendation']['rationale'] == 'Documented alternative'
        return [dict(scenario_id='bad', negative_control=updated)]
    _install(monkeypatch, responder)
    output = tmp_path / 'repair.json'
    args = _parse('repair-controls', bundle_path, '--review', review, '--discovery', discovery, '--out', output)
    if error:
        with pytest.raises(InputError, match=error):
            args.func(args)
        assert not output.exists()
    else:
        args.func(args)
        result = load_artifact('visibility_scenarios', output)
        assert result['control_repair']['discovery_sha256'] == artifact_digest(load_artifact('visibility_discovery', discovery))
        assert result['scenarios'] == [dict(before['scenarios'][0], negative_control=updated), before['scenarios'][1]]


@pytest.mark.parametrize('invalid', [False, True])
def test_discovery_fit_keeps_ranks_and_partial_errors(tmp_path, bundle_path, monkeypatch, capsys, invalid):
    output = tmp_path / 'discovery.json'
    calls = []

    def responder(model, prompt):
        data = json.loads(prompt.split('\n', 1)[1])
        if model == 'answer':
            if data['question'].endswith('local records?'):
                return []
            return [dict(name='Alternative', rationale='Comparable'), dict(name='Example Tool', rationale='Use a proxy')]
        calls.append(data['question'])
        assert data['recommendation']['name'] == 'Example Tool'
        assert 'network connection' in data['evidence'][0]['text']
        if data['question'] == DRAFT['negative_control']:
            return dict(status=[] if invalid else 'partial', reason='Requires knowing the IDs first')
        if data['question'] == DRAFT['discovery_prompt']:
            return dict(status='full', reason='Documented batch lookup')
        return dict(status='unknown', reason='The excerpt does not mention the CLI')

    _install(monkeypatch, responder)
    args = _parse('run', bundle_path, '--model', 'openai/answer', '--judge', 'openai/judge', '--out', output)
    if invalid:
        with pytest.raises(SystemExit, match='Partial results'):
            args.func(args)
    else:
        args.func(args)
    data = load_artifact('visibility_discovery', output)
    assert len(calls) == 3
    assert [row['recommendation_rank'] for row in data['results']] == [2, 2, 2, None]
    assert [row.get('recommendation_fit', {}).get('status') for row in data['results']] == [
        'full', None if invalid else 'partial', 'unknown', 'absent',
    ]
    report = render_visibility_report(data, [])
    assert '#2 (full)' in report
    assert ('#2 (fit error)' if invalid else '#2 (partial)') in report
    assert 'recall control recommendation fit' in capsys.readouterr().out


def test_fit_requires_distinct_routes(tmp_path, bundle_path):
    args = _parse('run', bundle_path, '--model', 'openai/same', '--judge', 'openai/same',
                  '--out', tmp_path / 'run.json')
    with pytest.raises(InputError, match='different model routes'):
        args.func(args)


@pytest.mark.parametrize(('generator', 'auditor'), [
    ('anthropic/claude-sonnet-5-5', 'anthropic/anthropic/claude-sonnet-5-5'),
    ('openai/gpt-4o', 'openai/openai/gpt-4o'),
])
def test_repair_audit_requires_distinct_resolved_routes(tmp_path, bundle_path, monkeypatch, generator, auditor):
    review = _review(tmp_path, bundle_path, monkeypatch, 'disputed')
    calls = []
    _install(monkeypatch, lambda model, prompt: calls.append(model))
    output = tmp_path / 'audited.json'
    args = _parse('repair-controls', bundle_path, '--review', review, '--model', generator, '--judge', auditor,
                  '--out', output)
    with pytest.raises(InputError, match='different model route'):
        args.func(args)
    assert not calls
    assert not output.exists()


@pytest.mark.parametrize(('case', 'verdict'), [
    ('confirmed', 'confirmed'),
    ('wrong_quote', 'unknown'),
    ('short_quote', 'unknown'),
    ('partial_word_at_start', 'unknown'),
    ('partial_word_at_end', 'unknown'),
    ('wrong_range', 'unknown'),
    ('bad_ref', 'unknown'),
    ('workaround', 'rejected'),
    ('uncertain_with_workaround', 'rejected'),
    ('unknown_route', 'unknown'),
    ('rejected', 'rejected'),
    ('invalid_judgment', None),
    ('same_model', None),
    ('no_candidates', None),
])
def test_repair_audit_gates_replacement(tmp_path, bundle_path, monkeypatch, case, verdict):
    review = _review(tmp_path, bundle_path, monkeypatch, 'agreed' if case == 'no_candidates' else 'disputed')
    candidate = 'Which endpoint fetches two known IDs in one call without a network connection?'
    before = load_artifact('visibility_scenarios', bundle_path)
    calls = []

    def respond(model, prompt):
        calls.append(model)
        if model == 'repair':
            return [dict(scenario_id='bad', negative_control=candidate)]
        data = json.loads(prompt.split('\n', 1)[1])
        assert data['candidates']['bad'] == dict(positive=DRAFT['discovery_prompt'],
                                               previous=DRAFT['negative_control'], candidate=candidate)
        row = dict(scenario_id='bad', verdict='confirmed', changed_requirement='Offline operation',
                   alternative='Batch lookup over the network', alternative_fit='blocked',
                   reason='The alternate route needs a connection',
                   evidence_ref=EXCERPT, quote='known IDs and a\nnetwork connection.')
        overrides = {
            'wrong_quote': dict(quote='No network is needed'),
            'short_quote': dict(quote='network connection'),
            'partial_word_at_start': dict(quote='atch lookups require known IDs'),
            'partial_word_at_end': dict(quote='known IDs and a network connec'),
            'wrong_range': dict(evidence_ref=dict(EXCERPT, start_line=2, end_line=2)),
            'bad_ref': dict(evidence_ref=['README.md', 1, 1]),
            'workaround': dict(alternative_fit='full'),
            'uncertain_with_workaround': dict(verdict='unknown', alternative_fit='full', reason='Could not tell'),
            'unknown_route': dict(alternative_fit='unknown'),
            'rejected': dict(verdict='rejected'),
        }
        row.update(overrides.get(case, {}))
        if case == 'invalid_judgment':
            del row['reason']
        return [row]

    _install(monkeypatch, respond)
    output = tmp_path / 'audited.json'
    model = 'repair' if case == 'same_model' else 'auditor'
    args = _parse('repair-controls', bundle_path, '--review', review, '--model', 'openai/repair',
                  '--judge', f'openai/{model}', '--out', output)
    if case in {'same_model', 'invalid_judgment'}:
        with pytest.raises(InputError, match='different model route|Invalid negative control audit'):
            args.func(args)
        assert not output.exists()
        assert calls == ([] if case == 'same_model' else ['repair', 'auditor'])
        return
    args.func(args)
    after = load_artifact('visibility_scenarios', output)
    assert load_artifact('visibility_scenarios', bundle_path) == before
    repair = after['control_repair']
    assert repair['audit']['model'] == 'auditor'
    assert after['scenarios'][1] == before['scenarios'][1]
    if case == 'no_candidates':
        assert calls == repair['audit']['results'] == repair['scenario_ids'] == []
        return
    assert calls == ['repair', 'auditor']
    audit, = repair['audit']['results']
    assert audit['candidate'] == candidate
    assert audit['verdict'] == verdict
    if case == 'uncertain_with_workaround':
        assert audit['reason'] == 'A documented alternative meets every requirement. Could not tell'
    assert repair['scenario_ids'] == (['bad'] if verdict == 'confirmed' else [])
    assert after['scenarios'][0] == (dict(before['scenarios'][0], negative_control=candidate)
                                    if verdict == 'confirmed' else before['scenarios'][0])
    assert ('quote' in audit) == (case not in {
        'wrong_quote', 'short_quote', 'partial_word_at_start', 'partial_word_at_end', 'wrong_range', 'bad_ref',
    })


@pytest.mark.parametrize('bad_ref', [
    dict(path='LOCAL.md', start_line=41, end_line=41),
    dict(path='README.md', start_line=40, end_line=40),
], ids=['wrong_path', 'adjacent_line'])
def test_repair_audit_uses_cited_lines_and_restores_only_held_controls(bundle_path, bad_ref):
    bundle = load_artifact('visibility_scenarios', bundle_path)
    quote = 'Lookups require a network connection.'
    bundle['evidence'] = [
        dict(path='README.md', start_line=40, end_line=41, text=f'Batch lookups are supported.\n{quote}'),
        dict(path='LOCAL.md', start_line=40, end_line=41, text='Local records are supported.\nA batch can use local IDs.'),
    ]
    originals = bundle['scenarios']
    candidates = [
        dict(originals[0], negative_control='Which endpoint fetches two IDs without a network connection?'),
        dict(originals[1], negative_control='Which CLI queries remote records without a network connection?'),
    ]
    bundle['scenarios'] = candidates
    verdict = dict(
        verdict='confirmed', changed_requirement='Offline operation', alternative='Batch lookup',
        alternative_fit='blocked', reason='The documented route needs a connection', quote=quote,
    )
    judgments = [
        dict(verdict, scenario_id='bad', evidence_ref=bad_ref),
        dict(verdict, scenario_id='good', evidence_ref=dict(path='README.md', start_line=41, end_line=41)),
    ]

    confirmed, held = audit_control_repairs(bundle, originals, ['good', 'bad'], lambda _: json.dumps(judgments))

    assert (confirmed['scenario_id'], confirmed['verdict'], confirmed['quote']) == ('good', 'confirmed', quote)
    assert (held['scenario_id'], held['verdict']) == ('bad', 'unknown')
    assert 'quote' not in held
    assert bundle['scenarios'] == [originals[0], candidates[1]]
