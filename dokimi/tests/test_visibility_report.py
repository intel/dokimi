# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
from pathlib import Path

import pytest

from dokimi.files import InputError

from dokimi.report.visibility_report import render_visibility_report

_FIXTURES = Path(__file__).parent / 'fixtures' / 'artifacts'


def _discovery():
    return json.loads((_FIXTURES / 'visibility_discovery.v1.json').read_text())


def test_visibility_report_preserves_distinct_outcomes():
    discovery = _discovery()
    discovery['results'].extend([
        dict(scenario_id='cpu-clustering', condition='discovery', arm='recall',
             question='Which CPU library supports A | B?', recommendation_rank=2),
        dict(scenario_id='cpu-clustering', condition='control', arm='github', error_stage='search'),
    ])
    usage = dict(visibility=dict(product=discovery['product'], commit=discovery['commit'],
                                 phase='clean-install', arm='original',
                                 scenario_tasks={'cpu-clustering': 'cluster-data', 'usage-only': 'other-task'}),
                 model='solver',
                 results=[
                     dict(task='cluster-data', harness='codex', passed=True, reward=1, metrics={}),
                     dict(task='cluster-data', harness='codex', passed=False, reward=0, metrics={'visibility_stage': 'import'}),
                     dict(task='cluster-data', harness='codex', passed=False, reward=None, metrics={}),
                     dict(task='cluster-data', harness='codex', passed=False, reward=None, metrics={'dry_run': True}),
                 ])
    report = render_visibility_report(discovery, [usage])
    assert 'A &#124; B? | #2 | #1 | Miss | — / Error |' in report
    assert 'cluster-data · clean-install · original · codex (solver) — 1/2 pass, 1 error, 1 planned, stages import=1' in report
    assert '| usage-only | — | — | — | — | — / — | other-task — no trials |' in report


def test_visibility_report_rejects_mismatched_snapshot():
    with pytest.raises(ValueError, match='same product and commit'):
        render_visibility_report(_discovery(), [dict(visibility=dict(product='Demo Library', commit='b' * 40))])


def test_visibility_report_rejects_legacy_discovery():
    discovery = _discovery()
    discovery['results'][0].pop('scenario_id')
    with pytest.raises(ValueError, match='Regenerate'):
        render_visibility_report(discovery, [])


def test_visibility_report_cli_reads_artifacts(tmp_path):
    from dokimi.artifacts import save_artifact
    from dokimi.cli import build_parser

    discovery = _discovery()
    task_run = json.loads((_FIXTURES / 'task_runs.v1.json').read_text())
    task = task_run['results'][0]['task']
    task_run['visibility'] = dict(product=discovery['product'], commit=discovery['commit'],
                                  scenario_tasks={'cpu-clustering': task})
    usage = tmp_path / 'usage.json'
    save_artifact('task_runs', task_run, usage)
    report = tmp_path / 'nested' / 'report.md'
    args = build_parser().parse_args([
        'visibility', 'report', str(_FIXTURES / 'visibility_discovery.v1.json'),
        '--usage', str(usage), '--out', str(report),
    ])
    args.func(args)
    assert 'cpu-clustering' in report.read_text()
    assert task in report.read_text()

    args.output = usage
    with pytest.raises(InputError, match='differ from its input artifacts'):
        args.func(args)


def test_qualify_usage_requires_a_scored_negative_verdict():
    from copy import deepcopy

    from dokimi.report.visibility_report import qualify_usage

    oracle = dict(harnesses=['command:oracle'], visibility=dict(
        product='Demo', snapshot='a' * 64, scenario_tasks={'demo': 'demo-task'},
        task_input_sha256={'demo-task': 'b' * 64}),
        results=[dict(task='demo-task', passed=True, reward=1, metrics={})])
    negative = deepcopy(oracle)
    negative['results'][0].update(passed=False, reward=0)
    assert qualify_usage(oracle, negative) == {'demo-task': True}
    negative['results'][0]['metrics']['timed_out'] = True
    assert qualify_usage(oracle, negative) == {'demo-task': False}
    legacy = deepcopy(negative)
    del legacy['visibility']['task_input_sha256']
    with pytest.raises(ValueError, match='Rerun visibility usage'):
        qualify_usage(oracle, legacy)
    negative['visibility']['snapshot'] = 'b' * 64
    with pytest.raises(ValueError, match='same product snapshot'):
        qualify_usage(oracle, negative)


@pytest.mark.parametrize(('returncode', 'metrics'), [(0, {'task_budget_timeout': True}), (124, {})])
def test_qualify_usage_refuses_a_docker_timeout_as_negative_evidence(returncode, metrics):
    from copy import deepcopy

    from dokimi.report.visibility_report import qualify_usage

    oracle = dict(harnesses=['docker-oracle'], visibility=dict(
        product='Demo', snapshot='a' * 64, scenario_tasks={'demo': 'demo-task'},
        task_input_sha256={'demo-task': 'b' * 64}),
        results=[dict(task='demo-task', passed=True, returncode=0, reward=1, metrics={})])
    negative = deepcopy(oracle)
    negative['results'][0].update(passed=False, reward=0, returncode=returncode, metrics=metrics)
    assert qualify_usage(oracle, negative) == {'demo-task': False}


def test_visibility_journey_reports_joint_outcomes_and_keeps_timeout_failures():
    discovery = _discovery()
    usage = dict(visibility=dict(product=discovery['product'], commit=discovery['commit'], journey=True,
                                 scenario_tasks={'cpu-clustering': 'demo'}),
                 results=[
                     dict(task='demo', harness='command', passed=True, reward=1,
                          metrics=dict(visibility_journey=dict(retrieved=False, used=True))),
                     dict(task='demo', harness='command', passed=True, reward=1,
                          metrics=dict(visibility_journey=dict(retrieved=True, used=False))),
                     dict(task='demo', harness='command', passed=True, reward=1,
                          metrics=dict(visibility_journey=dict(retrieved=True, used=True))),
                     dict(task='demo', harness='command', passed=False, reward=0, metrics=dict(timed_out=True)),
                 ])
    report = render_visibility_report(discovery, [usage])
    assert '3/4 pass, target retrieved 2/3, target used 2/3, pass after target use 2/2, ' in report
    assert 'journey unobserved 1, discover, use and pass 1/4' in report
