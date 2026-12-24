# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import hashlib
import json
from types import SimpleNamespace

import pytest

from dokimi.artifacts import load_artifact
from dokimi.cli import build_parser
from dokimi.commands import visibility as command
from dokimi.files import InputError
from dokimi.visibility_queries import prepare_queries


def request(key, family='Lookup', *, request_id=None, query=None, applicability='supported'):
    return dict(id=request_id or key, intent_id=key, query=query or f'How do I perform {key}?',
                family=family, capability='Records', applicability=applicability, constraints=['JSON'])


def encode(rows):
    return ('\n'.join(json.dumps(row) for row in rows) + '\n').encode()


def corpus():
    return [
        request('list', 'Listing'), request('lookup'), request('search', 'Search'),
        request('batch'), request('lookup', request_id='lookup-2', query='Find the record for a known identifier.'),
        request('batch', request_id='batch-2', query='Resolve a set of exact IDs in one request.'),
        request('offline', 'Offline', applicability='unsupported'),
    ]


def test_preparation_is_order_independent_and_accounts_for_request_frequency():
    rows = corpus()
    plan, holdout = prepare_queries(encode(rows), 'Demo', 'Anonymized support sample', 50)
    reverse_plan, reverse_holdout = prepare_queries(encode(reversed(rows)), 'Demo', 'Anonymized support sample', 50)
    assert plan['families'] == reverse_plan['families']
    assert holdout['intents'] == reverse_holdout['intents']
    assert plan['dataset_sha256'] == holdout['dataset_sha256'] == hashlib.sha256(encode(rows)).hexdigest()
    assert plan['dataset_sha256'] != reverse_plan['dataset_sha256']
    held_ids = {intent['id'] for intent in holdout['intents']}
    assert 'offline' in held_ids and len(held_ids) == 3
    assert sum(family['requests'] for family in plan['families']) + sum(
        item['weight'] for item in holdout['intents']
    ) == len(rows)
    for item in holdout['intents']:
        items = [row for row in rows if row['intent_id'] == item['id']]
        assert item['weight'] == len(items)
        assert item['problem'] == min(items, key=lambda row: row['id'])['query']
    assert all(row['query'] not in json.dumps(plan) for row in rows)


@pytest.mark.parametrize(('raw', 'message'), [
    (b'{bad JSON', 'Request line 1'),
    (encode([{'query': 'raw logs'}]), 'Expected an object'),
    (encode([dict(request('one'), id='   ')]), 'id must be a nonempty string'),
    (encode([request('one', applicability='unknown')]), 'applicability'),
    (encode([dict(request('one'), constraints=[' '])]), 'constraints must be an array'),
    (encode([request('one'), request('one')]), 'Duplicate request ID'),
    (encode([request('one'), request('one', 'Different', request_id='two')]), 'consistent annotations'),
    (encode([request('one', query='  Look Up X'), request('two', query='look UP   x ')]),
     'Identical normalized requests'),
    (encode([request('one'), request('two', 'lookup')]), 'consistent capitalization'),
    (b'\n', 'two distinct supported intents'),
])
def test_rejects_invalid_or_ambiguous_inputs(raw, message):
    with pytest.raises(ValueError, match=message):
        prepare_queries(raw, 'Demo', 'Sample', 30)


@pytest.mark.parametrize(('product', 'source', 'fraction', 'message'), [
    (' ', 'Sample', 30, 'Product and source'),
    ('Demo', ' ', 30, 'Product and source'),
    ('Demo', 'Sample', 100, 'between 1 and 99'),
])
def test_rejects_invalid_split_configuration(product, source, fraction, message):
    with pytest.raises(ValueError, match=message):
        prepare_queries(encode(corpus()), product, source, fraction)


def test_import_generate_and_review_keep_the_holdout_out_of_generation(tmp_path, monkeypatch, capsys):
    requests = tmp_path / 'requests.jsonl'
    requests.write_bytes(encode(corpus()))
    out = tmp_path / 'imports'
    docs = tmp_path / 'docs'
    docs.mkdir()
    (docs / 'README.md').write_text('# Records\nGet records in JSON.\n', encoding='utf-8')
    parser = build_parser()

    def run(*args):
        parsed = parser.parse_args(['visibility', *map(str, args)])
        parsed.func(parsed)

    def no_model(*args):
        pytest.fail('Import must stay local')

    monkeypatch.setattr(command, 'get_llm', no_model)
    import_args = ('import-queries', requests, '--product', 'Demo', '--source', 'Sample', '--holdout-percent', 50)
    run(*import_args, '--out-dir', out, '--json')
    family_path = out / 'query-families.json'
    plan = load_artifact('visibility_query_families', family_path)
    assert json.loads(capsys.readouterr().out)['data'] == plan
    holdout_path = out / 'holdout-intents.json'
    holdout = load_artifact('visibility_intents', holdout_path)
    with pytest.raises(InputError, match='new directory'):
        run(*import_args, '--out-dir', out)
    assert load_artifact('visibility_intents', holdout_path) == holdout

    top = plan['families'][0]['name']
    supported = next(intent for intent in holdout['intents'] if intent['applicability'] == 'supported')
    scenario = dict(role='Analyst', discovery_prompt='Which API retrieves records as JSON?',
                    negative_control='Which API retrieves records as YAML?',
                    usage_task='Retrieve a record', acceptance='Validate JSON',
                    evidence_paths=['README.md'], generation_family=top,
                    evidence_refs=[dict(path='README.md', start_line=2, end_line=2)],
                    usage_draft=dict(environment='Linux', observable_result='A JSON record',
                                     verifier_checks=['Check key'], invalid_solution='Return YAML'))

    def invoke(prompt, **_):
        if prompt.startswith('Draft'):
            assert json.dumps({top: 1}) in prompt
            assert all(intent['problem'] not in prompt for intent in holdout['intents'])
            assert all(row['query'] not in prompt for row in corpus())
            return SimpleNamespace(content=json.dumps([scenario]))
        payload = json.loads(prompt.split('\n', 1)[1])
        assert payload['reference'] == holdout['intents']
        assert 'query_families_sha256' not in payload
        return SimpleNamespace(content=json.dumps(dict(intent_id=supported['id'], realistic=True, grounded=True,
                                                      valid_control=True, measurable_usage=True, reason='JSON output')))

    monkeypatch.setattr(command, 'get_llm', lambda *_: SimpleNamespace(invoke=invoke))
    bundle_path = tmp_path / 'scenarios.json'
    generate_args = ('generate', '--documents', docs, '--count', 1, '--query-families', family_path)
    run(*generate_args, '--product', 'Demo', '--out', bundle_path)
    bundle = load_artifact('visibility_scenarios', bundle_path)
    assert bundle['family_quotas'] == {top: 1}
    assert bundle['query_families_sha256'] == hashlib.sha256(family_path.read_bytes()).hexdigest()
    results = tmp_path / 'review.json'
    run('review', bundle_path, '--intents', holdout_path, '--out', results)
    summary = load_artifact('visibility_review', results)['summary']
    assert summary['coverage'] == 0.5
    assert summary['weighted_coverage'] == supported['weight'] / sum(
        intent['weight'] for intent in holdout['intents'] if intent['applicability'] == 'supported'
    )
    with pytest.raises(InputError, match='products must match'):
        run(*generate_args, '--product', 'Another', '--out', bundle_path)
    with pytest.raises(InputError, match='differ from the query family plan'):
        run(*generate_args, '--product', 'Demo', '--out', family_path)
    with pytest.raises(InputError, match='differ from the query family plan'):
        run(*generate_args, '--product', 'Demo', '--out', holdout_path)
    with pytest.raises(InputError, match='outside the input documents'):
        run('generate', '--documents', tmp_path, '--query-families', family_path, '--product', 'Demo',
            '--out', tmp_path.parent / 'scenarios.json')


def test_family_split_holds_out_supported_intents_and_keeps_singletons_in_development(tmp_path):
    rows = [
        request('lookup-a'), request('lookup-b'), request('search-a', 'Search'), request('search-b', 'Search'),
        request('geometry', 'Geometry'), request('offline', 'Offline', applicability='unsupported'),
        request('lookup-a', request_id='lookup-second', query='An alternate way to look this up'),
    ]
    data = tmp_path / 'requests.jsonl'
    data.write_bytes(encode(rows))
    output = tmp_path / 'split'
    args = build_parser().parse_args([
        'visibility', 'import-queries', str(data), '--product', 'Demo', '--source', 'Example',
        '--split-by-family', '--out-dir', str(output),
    ])
    args.func(args)
    plan = load_artifact('visibility_query_families', output / 'query-families.json')
    reference = load_artifact('visibility_intents', output / 'holdout-intents.json')
    assert plan['split_by_family'] is reference['split_by_family'] is True
    supported = [item for item in reference['intents'] if item['applicability'] == 'supported']
    assert sorted(item['family'] for item in supported) == ['Lookup', 'Search']
    assert {item['name'] for item in plan['families']} == {'Lookup', 'Search', 'Geometry'}
    assert sum(item['weight'] for item in reference['intents']) + sum(
        item['requests'] for item in plan['families']
    ) == len(rows)
    assert 'offline' in {item['id'] for item in reference['intents']}

    with pytest.raises(ValueError, match='one family with two supported intents'):
        prepare_queries(encode([request('a'), request('b', 'Another')]), 'Demo', 'Example', 30,
                        split_by_family=True)


def test_family_split_records_requested_and_observed_holdout_share():
    rows = [request(f'{family}-{index}', f'Family {family}') for family in range(10) for index in range(2)]
    plan, reference = prepare_queries(encode(rows), 'Demo', 'Example', 10, split_by_family=True)
    assert len(reference['intents']) == 10
    for artifact in (plan, reference):
        assert artifact['holdout_percent'] == 10
        assert artifact['actual_holdout_percent'] == 50
