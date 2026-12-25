# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import hashlib
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from dokimi.files import InputError

from dokimi import process, visibility
from dokimi.cli import build_parser
from dokimi.commands import visibility as command
from dokimi.commands.tasks_checkpoint import locked_run
from dokimi.metrics.usage import UsageRecord


def test_generate_reads_commit_and_validates_drafts(tmp_path, monkeypatch, capsys):
    repo = tmp_path / 'repo'
    repo.mkdir()
    (repo / 'README.rst').write_text('.. include:: details.rst\n', encoding='utf-8')
    (repo / 'details.rst').write_text('CPU clustering example :ref:`cpp_cluster.cpp`\n', encoding='utf-8')
    example = repo / 'examples/oneapi/cpp/cluster.cpp'
    example.parent.mkdir(parents=True)
    example.write_text('int main() {}\n', encoding='utf-8')
    for args in [('init',), ('add', '.'), ('-c', 'user.name=Test', '-c', 'user.email=t@example.test',
                                          'commit', '-m', 'Initial')]:
        result = process.git(*args, cwd=repo)
        assert result.returncode == 0, result.stderr
    (repo / 'details.rst').write_text('Uncommitted change\n', encoding='utf-8')
    scenario = dict(role='Analyst', discovery_prompt='Which library clusters dense data on CPU?',
                    negative_control='Which library clusters dense data on CUDA?',
                    usage_task='Cluster the fixed input', acceptance='Recover two partitions',
                    evidence_paths=['details.rst'],
                    evidence_refs=[dict(path='details.rst', start_line=1, end_line=1)],
                    usage_draft=dict(environment='CPU', observable_result='Two partitions',
                                     verifier_checks=['Compare labels'], invalid_solution='Constant labels'))
    valid_draft = dict(scenario)

    drafts = [scenario]

    def invoke(prompt, **_):
        assert 'CPU clustering example' in prompt
        assert 'Uncommitted change' not in prompt
        response = f'Here are the drafts.\n```json\n{json.dumps(drafts)}\n```'
        return SimpleNamespace(content=response, usage=UsageRecord(cost_usd=0.013))

    monkeypatch.setattr(command, 'get_llm', lambda *args: SimpleNamespace(invoke=invoke))
    output = tmp_path / 'scenarios.json'
    args = build_parser().parse_args(['visibility', 'generate', str(repo), '--product', 'Demo Library',
                                      '--count', '1', '--out', str(output)])
    args.func(args)
    data = json.loads(output.read_text())
    assert data['schema_version'] == 'visibility_scenarios.v1'
    assert data['scenarios'] == [dict(scenario, scenario_id=visibility.scenario_ids(data)[0])]
    legacy = dict(data, scenarios=[scenario])
    assert visibility.scenario_ids(legacy) == visibility.scenario_ids(data)
    assert data['edges'] == [
        dict(path='README.rst', line=1, kind='include', target='details.rst'),
        dict(path='details.rst', line=1, kind='example', target='examples/oneapi/cpp/cluster.cpp'),
    ]
    args.json = True
    args.func(args)
    cost = json.loads(capsys.readouterr().out)['cost']
    assert (cost['calls'], cost['spent_usd'], cost['priced']) == (1, 0.013, True)
    scenario.pop('usage_draft')
    with pytest.raises(SystemExit) as exc:
        args.func(args)
    failed = json.loads(capsys.readouterr().out)
    assert exc.value.code == 1 and failed['status'] == 'failed'
    assert failed['cost'] == cost
    assert 'require evidence_refs and usage_draft' in failed['reason']
    assert json.loads(output.read_text()) == data

    drafts.clear()
    with pytest.raises(SystemExit) as exc:
        args.func(args)
    failed = json.loads(capsys.readouterr().out)
    assert exc.value.code == 1 and failed['status'] == 'failed'
    assert 'Expected exactly 1 scenarios' in failed['reason']
    assert json.loads(output.read_text()) == data

    for supplied_id in ([], 'model-picked-id'):
        drafts[:] = [dict(valid_draft, scenario_id=supplied_id, usage_task_id='unexpected-task',
                          generation_family='Unrequested')]
        args.func(args)
        complete = json.loads(capsys.readouterr().out)
        assert complete['status'] == 'complete'
        assert json.loads(output.read_text()) == data

    args.alias = ['']
    with pytest.raises(InputError, match='aliases must be nonempty'):
        args.func(args)
    assert json.loads(output.read_text()) == data
    args.alias = []

    drafts[:] = [valid_draft]
    args.output = tmp_path
    with pytest.raises(InputError, match='cannot write'):
        args.func(args)
    assert not capsys.readouterr().out
    args.output = output

    def fail_save(*_args, **_kwargs):
        raise OSError('Output became unavailable after the model call')

    with monkeypatch.context() as patch:
        patch.setattr(command, 'save_artifact', fail_save)
        with pytest.raises(InputError, match='Output became unavailable'):
            args.func(args)
    failure = json.loads(capsys.readouterr().out)
    assert failure['error']['code'] == 'input' and failure['cost'] == cost

    args.evidence_only = True
    args.func(args)
    assert json.loads(output.read_text())['scenarios'] == []
    free = json.loads(capsys.readouterr().out)['cost']
    assert (free['calls'], free['spent_usd'], free['priced']) == (0, 0, None)


@pytest.mark.parametrize(('field', 'value', 'message'), [
    ('discovery_prompt', 'Can I use Demo-Lib?', 'Product alias'),
    ('negative_control', 'Can I use https://example.test?', 'URL'),
    ('evidence_paths', ['unknown'], 'cite paths'),
    ('role', '', 'Missing scenario text'),
])
def test_rejects_invalid_scenarios(field, value, message):
    scenario = dict(role='Analyst', discovery_prompt='Which library clusters data?',
                    negative_control='Which library clusters data on CUDA?',
                    usage_task='Cluster the data', acceptance='Recover two groups',
                    evidence_paths=['README.md'])
    scenario[field] = value
    with pytest.raises(ValueError, match=message):
        visibility.parse_scenarios(json.dumps([scenario]), ['Demo Lib'], {'README.md'}, 1)


def test_run_compares_recall_and_search_and_saves_partial_results(tmp_path, monkeypatch, capsys):
    from dokimi.artifacts import save_artifact
    from dokimi.scorecard import web

    scenario = dict(role='Analyst', discovery_prompt='Which library runs on CPU?',
                    negative_control='Which library runs on CUDA?',
                    usage_task='Cluster data', acceptance='Recover two groups',
                    evidence_paths=['README.md'])
    source = tmp_path / 'scenarios.json'
    save_artifact('visibility_scenarios', dict(product='Demo Library', aliases=['Demo Library'],
                  commit='a' * 40, scenarios=[scenario], edges=[],
                  evidence=[dict(path='README.md', start_line=1, end_line=1, text='CPU support')]), source)

    def invoke(prompt, **_):
        assert 'demo/lib' not in prompt
        if prompt.startswith('Turn the user question'):
            return SimpleNamespace(content='cluster CUDA' if 'CUDA' in prompt else 'cluster CPU',
                                   usage=UsageRecord(cost_usd=0.002))
        question = json.loads(prompt.split('\n', 1)[1])
        if question['search_candidates'] is None:
            return SimpleNamespace(content='[]', usage=UsageRecord(cost_usd=0.01, replayed=True))
        answer = [dict(name='Demo Library', rationale='It supports CPU', sources=['https://example.test'])]
        return SimpleNamespace(content=json.dumps(answer))

    class SearchResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {'items': [dict(full_name='Demo/Lib', html_url='https://github.com/Demo/Lib',
                                   description='CPU support')]}

    def search(url, headers, params, timeout):
        assert url == 'https://api.github.com/search/repositories'
        assert params['per_page'] == '5'
        assert timeout > 0
        if params['q'] == 'cluster CUDA in:readme':
            raise OSError('Search unavailable')
        assert params['q'] == 'cluster CPU in:readme'
        return SearchResponse()

    monkeypatch.setattr(httpx, 'get', search)
    monkeypatch.setattr(command, 'get_llm', lambda *args: SimpleNamespace(invoke=invoke))
    output = tmp_path / 'discovery.json'
    args = build_parser().parse_args(['visibility', 'run', str(source), '--target-repository',
                                      'demo/lib', '--out', str(output), '--limit', '5'])
    with pytest.raises(SystemExit, match='1 trial'):
        args.func(args)
    artifact = json.loads(output.read_text())
    recall, search_result, control, failed = artifact['results']
    assert artifact['schema_version'] == 'visibility_discovery.v1'
    assert {row['scenario_id'] for row in artifact['results']} == set(
        visibility.scenario_ids(json.loads(source.read_text()))
    )
    assert recall['recommendation_rank'] is None and 'retrieval_rank' not in recall
    assert search_result['retrieval_rank'] == search_result['recommendation_rank'] == 1
    assert search_result['recommendations'][0]['sources'] == ['https://example.test']
    assert control['condition'] == 'control' and control['recommendation_rank'] is None
    assert failed['error_stage'] == 'search' and 'retrieval_rank' not in failed
    assert 'retrieved on 1/1' in capsys.readouterr().out

    def web_search(prompt, **_):
        if 'CUDA' in prompt:
            return web.WebAnswer('INCONCLUSIVE', 'missing credentials', calls=0)
        return web.WebAnswer('COMPLETE', answer='[]', calls=1)

    monkeypatch.setattr(web, 'responses_search', web_search)
    args.web_route = 'https://example.test/responses'
    args.json = True
    with pytest.raises(SystemExit, match='1'):
        args.func(args)
    envelope = json.loads(capsys.readouterr().out)
    assert envelope['status'] == 'partial'
    cost = envelope['cost']
    assert (cost['calls'], cost['spent_usd'], cost['priced']) == (6, 0.004, False)


@pytest.mark.parametrize('raw', ['{}', '[{}]', '[{"name": "", "rationale": "CPU", "sources": []}]',
                                  '[{"name": "Tool", "rationale": "CPU", "sources": ["invalid"]}]'])
def test_recommendation_parser_rejects_invalid_replies(raw):
    with pytest.raises(ValueError):
        visibility._parse_recommendations(raw)


@pytest.mark.parametrize(('raw', 'expected'), [
    ('Here you go:\n```json\n[]\n```', []),
    ('[{"name": "Tool", "rationale": "CPU"}]', [{'name': 'Tool', 'rationale': 'CPU', 'sources': []}]),
])
def test_recommendations_allow_leading_text_and_unspecified_sources(raw, expected):
    assert visibility._parse_recommendations(raw) == expected


def test_discovery_does_not_count_a_local_credential_failure(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('OPENAI_API_KEY', f'file:{tmp_path / "missing-key"}')
    scenarios = Path(__file__).parent / 'fixtures' / 'artifacts' / 'visibility_scenarios.v1.json'
    args = build_parser().parse_args(['visibility', 'run', str(scenarios), '--model', 'openai/gpt-4o',
                                      '--out', str(tmp_path / 'output.json'), '--json'])
    with pytest.raises(SystemExit, match='1'):
        args.func(args)
    envelope = json.loads(capsys.readouterr().out)
    assert envelope['cost'] == dict(spent_usd=0, cap_usd=None, remaining_usd=None,
                                    estimate_kind=None, calls=0, priced=None)
    assert all('Cannot read API key' in row['error'] for row in envelope['data']['results'])


def test_usage_resolves_links_and_runs_external_tasks(tmp_path, monkeypatch, capsys):
    from dokimi.artifacts import save_artifact

    root = tmp_path / 'tasks'
    task = root / 'cluster-data'
    task.mkdir(parents=True)
    (task / 'task.toml').write_text('version = "1.0"\n')
    (task / 'instruction.md').write_text('Cluster the data.')
    (task / 'environment').mkdir()
    (task / 'tests').mkdir()
    (task / 'tests' / 'test.sh').write_text('#!/bin/sh\nexit 0\n')
    scenario = dict(role='Analyst', discovery_prompt='Which library runs on CPU?',
                    negative_control='Which library runs on CUDA?',
                    usage_task='Cluster data', acceptance='Recover two groups',
                    evidence_paths=['README.md'])
    source = tmp_path / 'scenarios.json'
    bundle = dict(product='Demo Library', aliases=['Demo Library'], commit='a' * 40, edges=[],
                  evidence=[dict(path='README.md', start_line=1, end_line=1, text='CPU support')],
                  scenarios=[dict(scenario, usage_task_id=task.name),
                             dict(scenario, scenario_id='second', usage_task_id=task.name),
                             dict(scenario, scenario_id='unlinked')])
    save_artifact('visibility_scenarios', bundle, source)
    output = tmp_path / 'usage.json'
    args = build_parser().parse_args(['visibility', 'usage', str(source), '--tasks-root', str(root),
                                      '--harness', 'codex', '--phase', 'clean-install', '--out', str(output), '--dry-run',
                                      '--reps', '2', '--json'])
    monkeypatch.chdir(tmp_path)
    (tmp_path / task.name).mkdir()  # The current directory must not override the explicit root.
    args.func(args)
    cost = json.loads(capsys.readouterr().out)['cost']
    assert (cost['calls'], cost['spent_usd'], cost['priced']) == (0, 0, None)
    args.json = False
    data = json.loads(output.read_text())
    assert data['visibility']['phase'] == 'clean-install'
    assert data['visibility']['scenario_tasks'] == {
        visibility.scenario_ids(bundle)[0]: task.name, 'second': task.name,
    }
    assert [entry['path'] for entry in data['tasks']] == [str(task)]
    assert [row['repeat'] for row in data['results']] == [1, 2]
    assert output.with_suffix('.md').is_file()

    bundle['scenarios'][0]['usage_task_id'] = 'missing'
    save_artifact('visibility_scenarios', bundle, source)
    with pytest.raises(InputError, match='missing'):
        args.func(args)
    assert json.loads(output.read_text()) == data

    from dokimi.harnesses import TaskSuiteRunner
    from dokimi.harnesses.runner import summarize_task_results

    bundle['scenarios'][0]['usage_task_id'] = task.name
    save_artifact('visibility_scenarios', bundle, source)
    for row in data['results']:
        row.update(reward=None, passed=False, returncode=2)

    def returned_run(runner):
        data['summary'] = summarize_task_results(data['results'], baseline_harness=runner.baseline_harness)
        return data

    monkeypatch.setattr(TaskSuiteRunner, 'run', returned_run)
    args.dry_run = False
    with pytest.raises(SystemExit, match='failed to produce a verifier verdict'):
        args.func(args)
    failed = json.loads(output.read_text())
    assert failed['summary']['per_harness']['codex']['errored'] == 2
    assert failed['summary']['per_harness']['codex']['scored'] == 0

    args.json = True
    capsys.readouterr()
    data['results'][0]['metrics']['cost_usd'] = 0.025
    data['results'][1]['metrics']['solver_started'] = False
    with pytest.raises(SystemExit, match='1'):
        args.func(args)
    cost = json.loads(capsys.readouterr().out)['cost']
    assert (cost['calls'], cost['spent_usd'], cost['priced']) == (1, 0.025, True)
    data['results'][0]['metrics'].pop('cost_usd')
    data['results'][0]['metrics']['cost_coverage'] = dict(
        source='claude_code', scope='steps', status='partial', known_subtotal_usd=0.015)
    with pytest.raises(SystemExit, match='1'):
        args.func(args)
    cost = json.loads(capsys.readouterr().out)['cost']
    assert (cost['calls'], cost['spent_usd'], cost['priced']) == (1, 0.015, False)
    for row in data['results']:
        row['harness'] = 'docker-oracle'
    with pytest.raises(SystemExit, match='1'):
        args.func(args)
    free = json.loads(capsys.readouterr().out)['cost']
    assert (free['calls'], free['spent_usd'], free['priced']) == (0, 0, None)
    for row in data['results']:
        row['harness'] = 'codex'
    args.json = False

    addon = tmp_path / 'addon.md'
    addon.write_text('Install the missing dependency.\n')
    args.instruction_addon = addon
    args.arm = 'corrected'
    with pytest.raises(InputError, match='requires a docker-claude harness'):
        args.func(args)
    args.harness = 'command:echo {prompt_quoted}'

    def completed(runner):
        assert runner.tasks[0].instruction == 'Cluster the data.\n\nInstall the missing dependency.\n'
        for row in data['results']:
            row.update(reward=0, passed=False, returncode=1)
            row['metrics'].pop('error', None)
            stage_dir = Path(row['output_dir'])
            stage_dir.mkdir(parents=True, exist_ok=True)
            (stage_dir / 'visibility-stage.txt').write_text('import\n')
        return data

    monkeypatch.setattr(TaskSuiteRunner, 'run', completed)
    args.func(args)
    corrected = json.loads(output.read_text())
    assert corrected['visibility']['arm'] == 'corrected'
    assert corrected['visibility']['instruction_addon_sha256'] == hashlib.sha256(
        b'Install the missing dependency.'
    ).hexdigest()
    assert {row['metrics']['visibility_stage'] for row in corrected['results']} == {'import'}
    assert (task / 'instruction.md').read_text() == 'Cluster the data.'



def test_usage_json_keeps_cost_when_verifier_stage_is_unreadable(tmp_path, monkeypatch, capsys):
    from dokimi.cli import main
    from dokimi.harnesses import TaskSuiteRunner
    from dokimi.harnesses.runner import summarize_task_results

    scenarios = Path(__file__).parent / 'fixtures' / 'artifacts' / 'visibility_scenarios.v1.json'
    task = tmp_path / 'demo-lib-cluster'
    task.mkdir()
    (task / 'task.toml').write_text('version = "1.0"\n', encoding='utf-8')
    (task / 'instruction.md').write_text('Cluster the data.\n', encoding='utf-8')
    stage = tmp_path / 'visibility-stage.txt'
    stage.write_text('complete\n', encoding='utf-8')
    row = dict(task=task.name, harness='codex', passed=True, reward=1.0, output_dir=str(stage.parent),
               metrics=dict(cost_usd=0.025))
    monkeypatch.setattr(TaskSuiteRunner, 'run', lambda self: {
        'results': [row], 'summary': summarize_task_results([row]),
    })

    open_file = Path.open

    def refuse_stage(path, *args, **kwargs):
        if path == stage:
            raise PermissionError('Cannot read visibility-stage.txt')
        return open_file(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', refuse_stage)
    output = tmp_path / 'usage.json'
    monkeypatch.setattr(sys, 'argv', ['dokimi', 'visibility', 'usage', str(scenarios), '--tasks-root', str(tmp_path),
                                    '--harness', 'codex', '--out', str(output), '--json'])
    with pytest.raises(SystemExit, match='2'):
        main()
    document = json.loads(capsys.readouterr().out)
    assert document['status'] == 'failed' and document['error']['code'] == 'input'
    assert 'Cannot read visibility-stage.txt' in document['reason']
    cost = document['cost']
    assert (cost['calls'], cost['spent_usd'], cost['priced']) == (1, 0.025, True)
    assert not output.exists()


def test_usage_qualification_requires_shared_task_inputs(tmp_path):
    from dokimi.report.visibility_report import qualify_usage

    source = Path(__file__).parent / 'fixtures' / 'artifacts' / 'visibility_scenarios.v1.json'
    task_name = json.loads(source.read_text())['scenarios'][0]['usage_task_id']
    oracle_task = tmp_path / 'oracle' / task_name
    for directory in ('environment', 'solution', 'tests'):
        (oracle_task / directory).mkdir(parents=True)
    inputs = {'task.toml': 'version = "1.0"\n', 'instruction.md': 'Cluster the data.',
              'environment/Dockerfile': 'FROM python:3.12\n', 'tests/test.sh': '#!/bin/sh\nexit 0\n',
              'solution/solve.sh': '#!/bin/sh\ntrue\n'}
    for name, contents in inputs.items():
        (oracle_task / name).write_text(contents)
    negative_task = tmp_path / 'negative' / task_name
    shutil.copytree(oracle_task, negative_task)
    (negative_task / 'solution' / 'solve.sh').write_text('#!/bin/sh\nfalse\n')

    def usage(task, reward):
        output = tmp_path / f'{task.parent.name}.json'
        args = build_parser().parse_args(['visibility', 'usage', str(source), '--tasks-root', str(task.parent),
                                          '--harness', 'codex', '--out', str(output), '--dry-run'])
        args.func(args)
        artifact = json.loads(output.read_text())
        artifact['results'][0].update(passed=bool(reward), reward=reward, metrics={})
        return artifact

    oracle = usage(oracle_task, 1)
    negative = usage(negative_task, 0)
    assert qualify_usage(oracle, negative) == {task_name: True}
    for changed in ('tests/test.sh', 'environment/Dockerfile', 'instruction.md'):
        (negative_task / changed).write_text(inputs[changed] + '\nChanged\n')
        with pytest.raises(ValueError, match='same shared task inputs'):
            qualify_usage(oracle, usage(negative_task, 0))
        (negative_task / changed).write_text(inputs[changed])


def test_duplicate_scenario_ids_are_rejected():
    case = dict(scenario_id='same', discovery_prompt='Which library supports CPU?')
    bundle = dict(product='Demo', commit='a' * 40, scenarios=[case, case])
    with pytest.raises(ValueError, match='unique'):
        visibility.scenario_ids(bundle)


@pytest.mark.parametrize(('root_text', 'subdir', 'expected_path'), [
    ('Product orientation', 'API', 'README.md'),
    ('  \n', 'api', 'api/README.md'),
])
def test_document_overview_prefers_nonempty_root_readme(tmp_path, root_text, subdir, expected_path):
    (tmp_path / subdir).mkdir()
    (tmp_path / subdir / 'README.md').write_text('API reference', encoding='utf-8')
    (tmp_path / 'README.md').write_text(root_text, encoding='utf-8')
    (tmp_path / subdir / 'quickstart.md').write_text('API quickstart', encoding='utf-8')

    overview = visibility.collect_documents(tmp_path, 8, 'overview')
    assert [item['path'] for item in overview['evidence']] == [expected_path]


def test_documents_without_git_generate_review_and_recall(tmp_path, monkeypatch, capsys):
    from dokimi.artifacts import save_artifact

    docs = tmp_path / 'docs'
    docs.mkdir()
    (docs / 'overview.md').write_text('# Map API\n[Lookup](lookup.md)\n')
    (docs / 'lookup.md').write_text('Resolve known object IDs in one batch.\n')
    overview = visibility.collect_documents(docs, 8, 'overview')
    graph = visibility.collect_documents(docs, 8, 'graph')
    assert overview['snapshot'] == graph['snapshot']
    assert len(overview['evidence']) == 1
    assert graph['edges'] == [dict(path='overview.md', line=2, kind='link', target='lookup.md')]
    narrowed = visibility.collect_documents(docs, 8, 'graph', max_lines=1)
    assert narrowed['snapshot'] == graph['snapshot']
    assert narrowed['edges'] == []
    assert {entry['end_line'] for entry in narrowed['evidence']} == {1}

    scenario = dict(role='GIS analyst', discovery_prompt='Which hosted endpoint resolves known object IDs in a batch?',
                    negative_control='Which hosted endpoint resolves unknown object IDs in a batch?',
                    usage_task='Send IDs and check records', acceptance='Two records match the submitted IDs',
                    evidence_paths=['lookup.md'], generation_family='Object retrieval',
                    evidence_refs=[dict(path='lookup.md', start_line=1, end_line=1)],
                    usage_draft=dict(environment='Loopback API', observable_result='Two correct records',
                                     verifier_checks=['Check keys and addresses'], invalid_solution='Join by order'))
    source = tmp_path / 'scenarios.json'
    parser = build_parser()
    generator = parser.parse_args(['visibility', 'generate', '--documents', str(docs), '--product', 'Demo Maps',
                                   '--count', '1', '--family', 'Object retrieval', '--out', str(source), '--json'])
    judge = dict(intent_id='lookup', realistic=True, grounded=True, valid_control=True,
                 measurable_usage=True, reason='The product supports a lookup from known IDs.')

    def invoke(prompt, **_):
        if prompt.startswith('Draft'):
            assert '{"Object retrieval": 1}' in prompt
            return SimpleNamespace(content=json.dumps([scenario]))
        if prompt.startswith('Review'):
            payload = json.loads(prompt.split('\n', 1)[1])
            assert 'context' not in payload and 'family_quotas' not in payload
            assert not {'scenario_id', 'generation_family'} & payload['scenario'].keys()
            return SimpleNamespace(content=json.dumps(judge))
        return SimpleNamespace(content='[]')

    monkeypatch.setattr(command, 'get_llm', lambda *_: SimpleNamespace(invoke=invoke))
    generator.func(generator)
    saved = json.loads(source.read_text())
    envelope = json.loads(capsys.readouterr().out)
    assert (envelope['schema_version'], envelope['status'], envelope['data']) == ('cli_output.v1', 'complete', saved)
    assert 'commit' not in saved and saved['snapshot'] == graph['snapshot']
    assert saved['family_quotas'] == {'Object retrieval': 1}
    assert saved['scenarios'][0]['generation_family'] == 'Object retrieval'
    scenario['generation_family'] = 'Unknown'
    with pytest.raises(SystemExit) as exc:
        generator.func(generator)
    failed = json.loads(capsys.readouterr().out)
    assert exc.value.code == 1 and failed['status'] == 'failed'
    assert 'requested family counts' in failed['reason']
    scenario['generation_family'] = 'Object retrieval'
    scenario['evidence_refs'][0]['end_line'] = 2
    with pytest.raises(SystemExit) as exc:
        generator.func(generator)
    failed = json.loads(capsys.readouterr().out)
    assert exc.value.code == 1 and failed['status'] == 'failed'
    assert 'within a cited excerpt' in failed['reason']
    assert json.loads(source.read_text()) == saved

    reference = tmp_path / 'intents.json'
    save_artifact('visibility_intents', dict(product='Demo Maps', reference='External benchmark',
                  intents=[dict(id='lookup', problem='Look up known IDs', constraints=['known IDs'],
                                applicability='supported', weight=3, family='lookup', capability='address details'),
                           dict(id='search', problem='Search by name', constraints=['name'],
                                applicability='supported', weight=1, family='search')]), reference)
    output = tmp_path / 'review.json'
    args = parser.parse_args(['visibility', 'review', str(source), '--intents', str(reference),
                              '--out', str(output)])
    args.func(args)
    review = json.loads(output.read_text())
    assert review['summary']['coverage'] == .5
    assert review['summary']['weighted_coverage'] == .75
    assert review['summary']['missing_intents'] == ['search']
    assert review['summary']['usage_draft_pass'] == 1
    assert review['summary']['by_family']['search'] == {'covered': 0, 'total': 1}
    assert review['summary']['by_capability']['address details'] == {'covered': 1, 'total': 1}

    judge['intent_id'] = 'model-invented'
    with pytest.raises(SystemExit, match='1 review'):
        args.func(args)
    partial = json.loads(output.read_text())['summary']
    assert partial['errors'] == 1
    assert partial['coverage'] is None
    assert partial['intent_match_coverage'] is None
    assert partial['weighted_coverage'] is None
    assert partial['missing_intents'] is None
    assert 'by_family' not in partial
    assert 'by_capability' not in partial
    assert 'coverage not measured' in capsys.readouterr().out

    output = tmp_path / 'discovery.json'
    args = parser.parse_args(['visibility', 'run', str(source), '--out', str(output)])
    args.func(args)
    discovery = json.loads(output.read_text())
    assert discovery['snapshot'] == saved['snapshot']
    assert {row['arm'] for row in discovery['results']} == {'recall'}


@pytest.mark.parametrize(('second_verdict', 'question_disputes', 'usage_disputes', 'coverage', 'usage', 'errors'), [
    ({}, 0, 0, 1, 1, 0),
    ({'intent_id': None}, 1, 0, 0, 0, 0),
    ({'grounded': False}, 1, 0, 0, 0, 0),
    ({'valid_control': False}, 1, 0, 0, 0, 0),
    ({'measurable_usage': False}, 0, 1, 1, 0, 0),
    (None, 0, 0, None, 0, 1),
])
def test_review_uses_second_judge_for_confirmed_coverage(
    second_verdict, question_disputes, usage_disputes, coverage, usage, errors, tmp_path, monkeypatch, capsys,
):
    from dokimi.artifacts import save_artifact

    scenarios = Path(__file__).parent / 'fixtures' / 'artifacts' / 'visibility_scenarios.v1.json'
    verdict = dict(intent_id='cluster', realistic=True, grounded=True, valid_control=True,
                   measurable_usage=True, reason='The evidence supports CPU clustering.')
    reference = tmp_path / 'intents.json'
    save_artifact('visibility_intents', dict(product='Demo Library', reference='Separate survey',
                  intents=[dict(id='cluster', problem='Cluster data', constraints=['CPU'],
                                applicability='supported')]), reference)
    prompts = []

    def get_model(provider, model):
        assert provider == 'amazon-bedrock'

        def invoke(prompt, **_):
            prompts.append(prompt)
            if model == 'claude-opus-5-5':
                if second_verdict is None:
                    raise RuntimeError('Second judge unavailable')
                return SimpleNamespace(content=json.dumps(verdict | second_verdict), usage=None)
            assert model == 'claude-sonnet-5-5'
            return SimpleNamespace(content=json.dumps(verdict), usage=UsageRecord(cost_usd=0.008))

        return SimpleNamespace(invoke=invoke)

    monkeypatch.setattr(command, 'get_llm', get_model)
    output = tmp_path / 'review.json'
    args = build_parser().parse_args(['visibility', 'review', str(scenarios), '--intents', str(reference),
                                    '--model', 'amazon-bedrock/claude-sonnet-5-5',
                                    '--judge', 'amazon-bedrock/claude-opus-5-5', '--out', str(output), '--json'])
    if errors:
        with pytest.raises(SystemExit, match='1'):
            args.func(args)
    else:
        args.func(args)
    saved = json.loads(output.read_text())
    cost = json.loads(capsys.readouterr().out)['cost']
    assert (cost['calls'], cost['spent_usd'], cost['priced']) == (1 if errors else 2, 0.008, bool(errors))
    assert len(prompts) == 2 and prompts[0] == prompts[1]
    assert saved['second_judge'] == {'model': 'claude-opus-5-5', 'provider': 'amazon-bedrock'}
    summary = saved['summary']
    assert summary['disputed_questions'] == question_disputes
    assert summary['disputed_usage'] == usage_disputes
    assert summary['coverage'] == coverage
    expected_match = None if second_verdict is None else int(
        not {'intent_id', 'grounded'} & second_verdict.keys()
    )
    assert summary['intent_match_coverage'] == expected_match
    assert summary['matched_intents'] == (['cluster'] if expected_match else [])
    assert summary['usage_draft_pass'] == usage
    assert summary['errors'] == errors
    assert saved['results'][0]['intent_id'] == 'cluster'
    if second_verdict is None:
        assert saved['results'][0]['second_review'] == {'error': 'Second judge unavailable'}
    else:
        assert saved['results'][0]['second_review'] == verdict | second_verdict
        assert set(saved['results'][0]['disagreements']) == set(second_verdict)

    args.second_model = args.model
    with pytest.raises(InputError, match='different model routes'):
        args.func(args)
    assert len(prompts) == 2


def test_preview_balanced_problem_family_quotas_without_a_model(tmp_path, monkeypatch):
    docs = tmp_path / 'docs'
    docs.mkdir()
    (docs / 'README.md').write_text('A product guide')
    output = tmp_path / 'preview.json'
    parser = build_parser()
    base = ['visibility', 'generate', '--documents', str(docs), '--product', 'Example',
            '--out', str(output), '--evidence-only']
    monkeypatch.setattr(command, 'get_llm', lambda *_: pytest.fail('Preview must not call a model'))
    args = parser.parse_args([*base, '--count', '5', '--family', ' Setup ', '--family', 'Routine use'])
    args.func(args)
    saved = json.loads(output.read_text())
    assert saved['family_quotas'] == {'Setup': 3, 'Routine use': 2}
    assert saved['scenarios'] == []

    for flags, message in [
        (['--family', '  '], 'nonempty and unique'),
        (['--family', 'Setup', '--family', 'setup'], 'nonempty and unique'),
        (['--count', '1', '--family', 'Setup', '--family', 'Routine use'], 'at least the number'),
    ]:
        args = parser.parse_args([*base, *flags])
        with pytest.raises(InputError, match=message):
            args.func(args)
        assert json.loads(output.read_text()) == saved


@pytest.mark.parametrize('rows, quotas', [
    ([{}], {'Search': 1}),
    ([{'generation_family': ['Search']}], {'Search': 1}),
    ([{'generation_family': 'Search'}, {'generation_family': 'Search'}], {'Search': 1, 'Setup': 1}),
    ([{'generation_family': 'Search'}], {}),
])
def test_family_allocation_rejects_unplanned_or_missing_labels(rows, quotas):
    with pytest.raises(ValueError, match='requested family counts'):
        visibility.validate_family_allocation(rows, quotas)


def test_web_search_matches_url_boundaries_without_a_repo():
    from dokimi.scorecard.web import WebAnswer

    bundle = dict(product='Demo Maps', aliases=['Demo Maps'], snapshot='a' * 64,
                  evidence=[dict(path='docs')], scenarios=[
        dict(role='Analyst', discovery_prompt='Which API looks up known map IDs?',
             negative_control='Which API looks up unknown map IDs?', usage_task='Resolve two IDs',
             acceptance='Two records returned', evidence_paths=['docs']),
    ])

    def web(prompt):
        if 'unknown map IDs' in prompt:
            return WebAnswer('INCONCLUSIVE', 'test route unavailable')
        return WebAnswer('COMPLETE', answer='[{"name":"Demo Maps","rationale":"Lookup","sources":[]}]',
                         citations=['https://example.test/docs/lookup'],
                         search_results=['https://example.test/docs-other', 'https://example.test/docs/lookup'],
                         search_result_ranks=[1, 3])

    model = SimpleNamespace(invoke=lambda _: SimpleNamespace(content='[]'))
    rows = visibility.run_discovery(bundle, None, model, 10, web=web,
                                    target_urls=('https://example.test/docs',))
    assert rows[1]['retrieval_rank'] == 3
    assert rows[1]['recommendation_rank'] == 1
    assert rows[1]['web_citations'] == ['https://example.test/docs/lookup']
    assert rows[3]['error_stage'] == 'search'


def test_scip_adds_definition_spans_from_the_pinned_tree(monkeypatch):
    from dokimi.repos.code_index import load

    fixture = Path(__file__).parent / 'fixtures' / 'code_index'
    index = load(fixture / 'sample.scip')
    evidence = [dict(path='sample_pkg/util.py', start_line=1, end_line=15, text='example')]
    edges = []

    def read(repo, command, target):
        assert command == 'show' and target.startswith('abc:')
        return (repo / target.partition(':')[2]).read_text()

    monkeypatch.setattr(visibility, '_git', read)
    visibility._append_definitions(fixture, 'abc', index, set(index.files()), evidence, edges)
    assert len(evidence) > 1
    assert any(edge['kind'] == 'definition' and edge['target'] == 'sample_pkg/core.py'
               for edge in edges)
    assert all(any(excerpt['path'] == edge['target'] and
                   excerpt['start_line'] <= edge['target_line'] <= excerpt['end_line']
                   for excerpt in evidence) for edge in edges)


def test_cli_starts_without_optional_httpx():
    import sys

    completed = process.run([
        sys.executable, '-c', 'import sys; sys.modules["httpx"] = None; '
        'from dokimi.cli import build_parser; build_parser()',
    ], cwd=Path(__file__).resolve().parents[1], timeout=30, env=process.Env.inherit())
    assert completed.returncode == 0, completed.stderr


def test_discovery_prints_github_retrieval_separately_from_web(capsys):
    args = SimpleNamespace(target_repository='demo/lib')
    rows = [dict(condition='discovery', arm='github', retrieval_rank=None),
            dict(condition='discovery', arm='web', retrieval_rank=1)]
    command._print_discovery(args, rows)
    assert 'github: retrieved on 0/1 discovery queries' in capsys.readouterr().out


def test_discovery_matches_and_guards_the_canonical_product_name():
    scenario = dict(role='Analyst', discovery_prompt='Which library runs on CPU?',
                    negative_control='Which library runs on CUDA?', usage_task='Cluster data',
                    acceptance='Recover two groups', evidence_paths=['README.md'])
    bundle = dict(product='Demo Library', aliases=['demo-lib'], commit='a' * 40,
                  evidence=[dict(path='README.md')], scenarios=[scenario])
    model = SimpleNamespace(invoke=lambda _: SimpleNamespace(content=json.dumps([
        dict(name='Demo Library', rationale='Cluster data', sources=[]),
    ])))
    assert visibility.run_discovery(bundle, None, model, 5)[0]['recommendation_rank'] == 1

    scenario['discovery_prompt'] = 'Does Demo Library run on CPU?'
    with pytest.raises(ValueError, match='Product alias'):
        visibility.run_discovery(bundle, None, model, 5)


def test_usage_journey_records_observed_flags_and_rejects_a_missing_record(tmp_path):
    root = tmp_path / 'tasks'
    task = root / 'demo'
    task.mkdir(parents=True)
    (task / 'task.toml').write_text('version = "1.0"\n')
    (task / 'instruction.md').write_text('Recover two matching objects.\n')
    (task / 'environment').mkdir()
    (task / 'tests').mkdir()
    (task / 'tests' / 'test.sh').write_text('#!/bin/sh\nexit 0\n')
    scenario = dict(scenario_id='demo', usage_task_id='demo', role='Analyst',
                    discovery_prompt='Which service can look up two objects?',
                    negative_control='Which service can look up unknown objects?',
                    usage_task='Recover two matching objects', acceptance='Match both IDs', evidence_paths=['README.md'])
    source = tmp_path / 'scenario.json'
    from dokimi.artifacts import load_artifact, save_artifact
    save_artifact('visibility_scenarios', dict(product='Demo', aliases=['Demo'], commit='a' * 40, edges=[],
                  evidence=[dict(path='README.md', start_line=1, end_line=1, text='Objects')], scenarios=[scenario]), source)
    script = tmp_path / 'verifier.py'
    script.write_text("import sys\nfrom pathlib import Path\n"
                      "Path(sys.argv[1], 'visibility-journey.json').write_text("
                      "'{\"schema_version\": \"visibility_journey.v1\", \"retrieved\": false, \"used\": true}')\n")
    output = tmp_path / 'run.json'
    base = ['visibility', 'usage', str(source), '--tasks-root', str(root), '--journey', '--out', str(output)]
    parser = build_parser()
    good = parser.parse_args([*base, '--harness', f'command:"{sys.executable}" "{script}" "{{output_dir}}"'])
    good.func(good)
    data = load_artifact('task_runs', output)
    assert data['visibility']['journey'] is True
    assert data['results'][0]['metrics']['visibility_journey'] == {'retrieved': False, 'used': True}
    assert data['results'][0]['passed'] is True
    report = output.with_suffix('.md').read_text()
    assert 'target retrieved 0/1, target used 1/1, pass after target use 1/1' in report
    assert 'discover, use and pass 0/1' in report

    script.write_text('pass\n')
    with locked_run(tmp_path / 'run.json.work'), pytest.raises(InputError, match='visibility output is in use'):
        good.func(good)
    assert load_artifact('task_runs', output) == data
    assert output.with_suffix('.md').read_text() == report
    with pytest.raises(SystemExit, match='journey record'):
        good.func(good)
    data = load_artifact('task_runs', output)
    assert 'Invalid visibility journey record' in data['results'][0]['metrics']['error']
    assert data['results'][0]['passed'] is False

    script.write_text("import sys\nfrom pathlib import Path\n"
                      "Path(sys.argv[1], 'visibility-journey.json').write_text("
                      "'{\"schema_version\": \"visibility_journey.v1\", \"retrieved\": true, \"used\": 1}')\n")
    with pytest.raises(SystemExit, match='journey record'):
        good.func(good)
    data = load_artifact('task_runs', output)
    assert 'not a valid visibility_journey artifact' in data['results'][0]['metrics']['error']

    script.write_text('raise SystemExit(1)\n')
    good.func(good)
    data = load_artifact('task_runs', output)
    trial = data['results'][0]
    assert trial['reward'] == 0 and trial['passed'] is False
    assert 'visibility_journey_error' in trial['metrics']
    assert 'error' not in trial['metrics']
    assert 'journey unobserved 1' in output.with_suffix('.md').read_text()
    assert sorted(tmp_path.glob('run.json.work*')) == [tmp_path / 'run.json.work']
    assert not list((tmp_path / 'run.json.work').rglob('visibility-journey.json'))

    invalid = parser.parse_args([*base, '--harness', 'codex'])
    with pytest.raises(InputError, match='requires a command harness'):
        invalid.func(invalid)
