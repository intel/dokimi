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


def test_frozen_manifest_keeps_membership_and_separates_weights(tmp_path):
    from dokimi.visibility_split import frozen_split

    rows = [request(f'i{i}', 'Home repair', applicability='unsupported' if i == 10 else 'supported')
            for i in range(1, 12)]
    rows.append(dict(rows[1], id='repeat'))
    plan, reference, baseline = frozen_split(encode(rows), 'demo', 'synthetic')
    _, reverse, manifest = frozen_split(encode(reversed(rows)), 'demo', 'synthetic', prior=baseline)
    assert baseline['semantic_sha256'] == manifest['semantic_sha256']
    assert baseline['dataset_sha256'] != manifest['dataset_sha256']
    assert [row['id'] for row in reverse['intents']] == ['i10', 'i2', 'i5', 'i6']
    assert manifest['revision'] == 2 and manifest['lineage'] == baseline['lineage']
    assert [row['id'] for row in reference['intents']] == ['i10', 'i2', 'i5', 'i6']
    assert plan['families'] == [{'name': 'Home repair', 'requests': 7}]
    extra = [request('i21', 'Home repair'), dict(rows[1], id='aaa', query='A separate occurrence')]
    plan, updated, manifest = frozen_split(encode(rows + extra), 'demo', 'synthetic', prior=baseline)
    assert [row['id'] for row in updated['intents']] == ['i10', 'i2', 'i5', 'i6']
    assert updated['intents'][1]['problem'] == reference['intents'][1]['problem']
    assert updated['intents'][1]['weight'] == 3
    assert manifest['intents']['i21']['partition'] == 'quarantine'
    assert manifest['intents']['i2']['original_weight'] == 2
    assert manifest['intents']['i2']['current_weight'] == 3
    assert manifest['reference_comparable'] and not manifest['weighted_comparable']
    assert plan['families'] == [{'name': 'Home repair', 'requests': 7}]
    assert 'i21' not in json.dumps(plan) and 'separate occurrence' not in json.dumps(plan)

    _, _, fixed = frozen_split(encode(rows), 'demo', 'synthetic', fixed_weights=True)
    _, updated, manifest = frozen_split(encode(rows + extra), 'demo', 'synthetic', prior=fixed)
    assert manifest['weighted_comparable'] and updated['intents'][1]['weight'] == 2

    reduced = [row for row in rows if row['intent_id'] not in {'i2', 'i5', 'i6'}]
    _, unavailable, manifest = frozen_split(encode(reduced), 'demo', 'synthetic', prior=baseline)
    assert unavailable is None
    assert manifest['intents']['i2']['missing'] and not manifest['reference_comparable']


def test_frozen_manifest_cli_rejects_changes_and_preserves_the_baseline(tmp_path, capsys):
    parser = build_parser()
    requests = tmp_path / 'requests.jsonl'
    before = tmp_path / 'v1'
    after = tmp_path / 'v2'
    baseline = tmp_path / 'private' / 'split.json'
    static = ['visibility', 'import-queries', str(requests), '--product', 'Demo', '--source', 'Sample']

    def run(*argv):
        parsed = parser.parse_args([*static, *map(str, argv)])
        parsed.func(parsed)

    rows = corpus()
    requests.write_bytes(encode(rows))
    run('--write-manifest', baseline, '--out-dir', before)
    original = baseline.read_bytes()
    requests.write_bytes(encode(rows + [request('new')]))
    with pytest.raises(InputError, match="New intent 'new' is not in the manifest"):
        run('--reuse-manifest', baseline, '--new-intents', 'reject', '--out-dir', after)
    with pytest.raises(InputError, match='new lineage'):
        run('--reuse-manifest', baseline, '--market', 'different', '--out-dir', after)
    changed = [dict(row, constraints=['changed']) if row['intent_id'] == 'batch' else row for row in rows]
    requests.write_bytes(encode(changed))
    with pytest.raises(InputError, match='changed'):
        run('--reuse-manifest', baseline, '--out-dir', after)
    requests.write_bytes(encode(rows + [rows[0]]))
    with pytest.raises(InputError, match='Duplicate request ID'):
        run('--reuse-manifest', baseline, '--out-dir', after)
    requests.write_bytes(encode(rows + [request('new')]))
    with pytest.raises(InputError):
        run('--write-manifest', baseline, '--out-dir', after)
    assert not after.exists()
    run('--reuse-manifest', baseline, '--new-intents', 'development', '--out-dir', after)
    assert baseline.read_bytes() == original
    manifest = load_artifact('visibility_split_manifest', after / 'split-manifest.json')
    assert manifest['intents']['new']['partition'] == 'development'
    assert capsys.readouterr().out


def _visibility_command(*args):
    parsed = build_parser().parse_args(['visibility', *map(str, args)])
    parsed.func(parsed)


def _import_with_manifest(requests, output, *args):
    _visibility_command('import-queries', requests, '--product', 'Demo', '--source', 'Sample',
                        '--out-dir', output, *args)


def test_generation_refuses_overwriting_the_private_manifest(tmp_path):
    requests = tmp_path / 'requests.jsonl'
    requests.write_bytes(encode(corpus()))
    output = tmp_path / 'output'
    manifest = output / 'split-manifest.json'
    _import_with_manifest(requests, output, '--write-manifest', manifest)
    original = manifest.read_bytes()
    docs = tmp_path / 'docs'
    docs.mkdir()
    (docs / 'README.md').write_text('# Records\nGet records in JSON.\n', encoding='utf-8')

    with pytest.raises(InputError, match='differ from the query family plan'):
        _visibility_command('generate', '--documents', docs, '--query-families', output / 'query-families.json',
                            '--product', 'Demo', '--evidence-only', '--out', manifest)
    assert manifest.read_bytes() == original


def test_new_intent_policy_keeps_existing_quarantine_partition():
    from dokimi.visibility_split import frozen_split

    rows = corpus()
    _, _, baseline = frozen_split(encode(rows), 'demo', 'synthetic')
    rows.append(request('quarantined', 'Quarantined'))
    plan, _, parent = frozen_split(encode(rows), 'demo', 'synthetic', prior=baseline)
    plan_with_new, _, revision = frozen_split(encode([*rows, request('added', 'Added')]), 'demo',
                                              'synthetic', prior=parent, new_intents='development')

    assert revision['intents']['quarantined']['partition'] == 'quarantine'
    assert revision['intents']['added']['partition'] == 'development'
    assert {row['name'] for row in plan_with_new['families']} == {row['name'] for row in plan['families']} | {'Added'}



def test_quarantined_intents_do_not_change_the_observed_holdout_share():
    from dokimi.visibility_split import frozen_split

    rows = corpus()
    plan, _, baseline = frozen_split(encode(rows), 'demo', 'synthetic')
    added = [request('new-a', 'New'), request('new-b', 'New')]
    replay, _, manifest = frozen_split(encode(rows + added), 'demo', 'synthetic', prior=baseline)

    assert manifest['intents']['new-a']['partition'] == 'quarantine'
    assert replay['actual_holdout_percent'] == plan['actual_holdout_percent'] == 40


def test_frozen_manifest_strips_market_and_lineage():
    from dokimi.visibility_split import frozen_split

    rows = encode(corpus())
    for option in ('market', 'lineage'):
        with pytest.raises(ValueError, match='must be nonempty'):
            frozen_split(rows, 'demo', 'synthetic', **{option: ' \t'})
    _, _, baseline = frozen_split(rows, 'demo', 'synthetic', market='us ', lineage=' main')
    assert baseline['split']['market'] == 'us' and baseline['lineage'] == 'main'
    _, _, revision = frozen_split(rows, 'demo', 'synthetic', prior=baseline, market='us', lineage='main')
    assert revision['revision'] == 2


def test_replay_rejects_frozen_wording_reassigned_to_a_different_intent():
    from dokimi.visibility_split import frozen_split

    rows = corpus()
    _, reference, baseline = frozen_split(encode(rows), 'demo', 'synthetic')
    held = next(row for row in reference['intents'] if row['applicability'] == 'supported')
    restored = [row for row in rows if row['query'] != held['problem']]
    restored.append(request(held['id'], held['family'], request_id='remaining', query='The same need in other words.'))
    imitator = next(row for row in rows if baseline['intents'][row['intent_id']]['partition'] == 'development')
    reused = '  '.join(held['problem'].upper().split())
    restored.append(request(imitator['intent_id'], imitator['family'], request_id='reassigned', query=reused))

    with pytest.raises(ValueError, match='Identical normalized requests'):
        frozen_split(encode(restored), 'demo', 'synthetic', prior=baseline)


def test_frozen_import_envelope_preserves_plan_artifact(tmp_path, capsys):
    requests = tmp_path / 'requests.jsonl'
    requests.write_bytes(encode(corpus()))
    output = tmp_path / 'initial'
    _import_with_manifest(requests, output, '--write-manifest', output / 'split-manifest.json', '--json')

    document = json.loads(capsys.readouterr().out)
    assert document['data'] == load_artifact('visibility_query_families', output / 'query-families.json')
    assert document['summary']['split'] == dict(revision=1, reference_comparable=True,
                                                 weighted_comparable=True, reference_available=True)


@pytest.mark.parametrize('problem', [None, '', '   \t'])
def test_reuse_rejects_manifest_without_reference_wording(tmp_path, problem):
    requests = tmp_path / 'requests.jsonl'
    requests.write_bytes(encode(corpus()))
    output = tmp_path / 'initial'
    manifest_path = output / 'split-manifest.json'
    _import_with_manifest(requests, output, '--write-manifest', manifest_path)
    manifest = load_artifact('visibility_split_manifest', manifest_path)
    entry = next(row for row in manifest['intents'].values() if row['partition'] == 'reference')
    entry['problem'] = problem
    bad_manifest = tmp_path / 'bad-manifest.json'
    bad_manifest.write_text(json.dumps(manifest), encoding='utf-8')

    with pytest.raises(InputError, match='bad-manifest.json is not a valid visibility_split_manifest artifact'):
        _import_with_manifest(requests, tmp_path / 'revision', '--reuse-manifest', bad_manifest)
    assert not (tmp_path / 'revision').exists()


def test_replay_publishes_surviving_reference_with_empty_development_plan(tmp_path):
    rows = corpus()
    requests = tmp_path / 'requests.jsonl'
    requests.write_bytes(encode(rows))
    initial = tmp_path / 'initial'
    manifest_path = initial / 'split-manifest.json'
    _import_with_manifest(requests, initial, '--write-manifest', manifest_path)
    baseline = load_artifact('visibility_split_manifest', manifest_path)
    reference_ids = {key for key, row in baseline['intents'].items() if row['partition'] == 'reference'}
    requests.write_bytes(encode(row for row in rows if row['intent_id'] in reference_ids))

    revision = tmp_path / 'revision'
    _import_with_manifest(requests, revision, '--reuse-manifest', manifest_path)
    family_path = revision / 'query-families.json'
    assert load_artifact('visibility_query_families', family_path)['families'] == []
    assert load_artifact('visibility_split_manifest', revision / 'split-manifest.json')['reference_comparable']
    holdout = load_artifact('visibility_intents', revision / 'holdout-intents.json')
    assert {row['id'] for row in holdout['intents']} == reference_ids

    docs = tmp_path / 'docs'
    docs.mkdir()
    (docs / 'README.md').write_text('# Records\nGet records in JSON.\n', encoding='utf-8')
    with pytest.raises(InputError, match='has no development families'):
        _visibility_command('generate', '--documents', docs, '--query-families', family_path, '--product', 'Demo',
                            '--evidence-only', '--out', tmp_path / 'scenarios.json')


@pytest.mark.parametrize('current', [b'', b' \n\t\n', encode([request('new')])])
def test_replay_without_development_or_reference_publishes_missing_diagnostics(tmp_path, capsys, current):
    requests = tmp_path / 'requests.jsonl'
    requests.write_bytes(encode(corpus()))
    initial = tmp_path / 'initial'
    manifest_path = initial / 'split-manifest.json'
    _import_with_manifest(requests, initial, '--write-manifest', manifest_path)
    baseline = load_artifact('visibility_split_manifest', manifest_path)
    capsys.readouterr()
    requests.write_bytes(current)
    if not current.strip():
        with pytest.raises(InputError, match='At least one annotated request'):
            _import_with_manifest(requests, tmp_path / 'empty-initial', '--write-manifest', tmp_path / 'empty.json')

    revision = tmp_path / 'revision'
    with pytest.raises(SystemExit) as exited:
        _import_with_manifest(requests, revision, '--reuse-manifest', manifest_path, '--json')
    assert exited.value.code == 3
    manifest = load_artifact('visibility_split_manifest', revision / 'split-manifest.json')
    assert manifest['revision'] == 2
    assert not manifest['reference_comparable']
    assert all(manifest['intents'][key]['missing'] and manifest['intents'][key]['current_weight'] == 0
               for key in baseline['intents'])
    assert not (revision / 'holdout-intents.json').exists()
    plan = load_artifact('visibility_query_families', revision / 'query-families.json')
    assert plan['families'] == []
    assert plan['actual_holdout_percent'] == 0
    document = json.loads(capsys.readouterr().out)
    assert document['status'] == 'partial'
    assert document['data'] == plan
    assert document['summary']['split'] == dict(revision=2, reference_comparable=False,
                                                 weighted_comparable=False, reference_available=False)


@pytest.mark.parametrize('percent', [1, 99])
def test_frozen_manifest_accepts_inclusive_holdout_limits(percent):
    from dokimi.visibility_split import frozen_split

    plan, reference, manifest = frozen_split(encode(corpus()), 'demo', 'synthetic', holdout_percent=percent)
    assert plan['holdout_percent'] == reference['holdout_percent'] == manifest['split']['holdout_percent'] == percent
