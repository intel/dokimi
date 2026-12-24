# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Join product discovery and executable task outcomes by scenario ID."""

from collections import Counter, defaultdict
from html import escape
from typing import Any, Iterable

from dokimi.harnesses.runner import is_errored
from dokimi.visibility import source_identity


def _cell(value: str) -> str:
    return escape(' '.join(value.splitlines())).replace('|', '&#124;')


def _rank(row: dict[str, Any], field: str) -> str:
    if field in row:
        rank = row[field]
        return 'Miss' if rank is None else f'#{rank}'
    if 'error_stage' in row:
        return 'Error'
    return '—'


def _recommendation(row: dict[str, Any]) -> str:
    rank = _rank(row, 'recommendation_rank')
    if 'fit_error' in row:
        return f'{rank} (fit error)'
    status = row.get('recommendation_fit', {}).get('status')
    return f'{rank} ({status})' if status and status != 'absent' else rank


def _journey_cells(rows: list[dict[str, Any]]) -> list[str]:
    recorded = [(row, row['metrics'].get('visibility_journey')) for row in rows
                if not is_errored(row) and row.get('reward') is not None]
    observed = [(row, trace) for row, trace in recorded
                if isinstance(trace, dict) and isinstance(trace.get('retrieved'), bool)
                and isinstance(trace.get('used'), bool)]
    if not recorded:
        return []
    if not observed:
        return [f'journey unobserved {len(recorded)}', f'discover, use and pass 0/{len(recorded)}']
    retrieved = sum(trace['retrieved'] for _, trace in observed)
    used = sum(trace['used'] for _, trace in observed)
    used_and_passed = sum(trace['used'] and row['passed'] for row, trace in observed)
    end_to_end = sum(trace['retrieved'] and trace['used'] and row['passed'] for row, trace in observed)
    unknown = len(recorded) - len(observed)
    return [f'target retrieved {retrieved}/{len(observed)}',
            f'target used {used}/{len(observed)}',
            f'pass after target use {used_and_passed}/{used}' if used else 'pass after target use —',
            *([f'journey unobserved {unknown}'] if unknown else []),
            f'discover, use and pass {end_to_end}/{len(recorded)}']


def render_usage_journey(usage: dict[str, Any]) -> str:
    if not usage['visibility'].get('journey'):
        return ''
    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in usage['results']:
        by_task[row['task']].append(row)
    lines = ['## Discovery and use in the same trial', '']
    for task, rows in by_task.items():
        cells = _journey_cells(rows)
        lines.append(f'- **{_cell(task)}** — {", ".join(cells) or "No scored trials"}')
    return '\n\n' + '\n'.join(lines) + '\n'


def _usage_cells(usage: dict[str, Any], task: str) -> list[str]:
    by_harness: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in usage['results']:
        if row['task'] == task:
            by_harness[row['harness']].append(row)

    cells = []
    for harness, rows in by_harness.items():
        errors = sum(is_errored(row) or (row.get('reward') is None and not row['metrics'].get('dry_run'))
                     for row in rows)
        planned = sum(row['metrics'].get('dry_run', False) and not is_errored(row) for row in rows)
        scored = len(rows) - errors - planned
        passed = sum(row.get('reward') is not None and not is_errored(row) and row['passed'] for row in rows)
        status = [f'{passed}/{scored} pass'] if scored else []
        if errors:
            status.append(f'{errors} error')
        if planned:
            status.append(f'{planned} planned')
        if usage['visibility'].get('journey'):
            status.extend(_journey_cells(rows))
        stages = Counter(row['metrics']['visibility_stage'] for row in rows
                         if 'visibility_stage' in row['metrics'])
        if stages:
            status.append('stages ' + ', '.join(f'{_cell(stage)}={count}' for stage, count in sorted(stages.items())))
        model = usage.get('model')
        phase = usage['visibility'].get('phase')
        arm = usage['visibility'].get('arm')
        label = ' · '.join(part for part in (task, phase, arm, harness) if part) + (f' ({model})' if model else '')
        cells.append(f'{_cell(label)} — {", ".join(status)}')
    return cells or [f'{_cell(task)} — no trials']


def _discovery_trials(discovery: dict[str, Any]) -> dict[str, dict[tuple[str, str], dict[str, Any]]]:
    trials: dict[str, dict[tuple[str, str], dict[str, Any]]] = defaultdict(dict)
    for row in discovery['results']:
        if 'scenario_id' not in row:
            raise ValueError('Discovery artifact lacks scenario IDs. Regenerate it with visibility run.')
        key = (row['condition'], row['arm'])
        scenario = trials[row['scenario_id']]
        if key in scenario:
            raise ValueError(f'Duplicate discovery trial for {row["scenario_id"]}, {key[0]}, {key[1]}')
        scenario[key] = row

    return trials


def render_visibility_report(discovery: dict[str, Any], usage_runs: list[dict[str, Any]]) -> str:
    """Preserve missing, failed and scored trials in a single Markdown view."""
    trials = _discovery_trials(discovery)
    usage_cells: dict[str, list[str]] = defaultdict(list)
    for run in usage_runs:
        context = run.get('visibility')
        if not context:
            raise ValueError('Task artifact lacks visibility links. Run it with visibility usage.')
        if (context['product'], source_identity(context)) != (discovery['product'], source_identity(discovery)):
            raise ValueError('Discovery and usage artifacts must use the same product and commit')
        for scenario_id, task in context['scenario_tasks'].items():
            usage_cells[scenario_id].extend(_usage_cells(run, task))

    identity = source_identity(discovery)
    label, value = next(iter(identity.items()))
    search_arms = [arm for arm in ('github', 'web') if any(
        cell[1] == arm for rows in trials.values() for cell in rows
    )]
    control_arms = ['recall', *search_arms]
    headers = ['Scenario', 'Discovery question', 'Recall recommendation']
    for arm in search_arms:
        name = 'GitHub' if arm == 'github' else 'Web'
        headers.extend((f'{name} retrieval', f'{name} recommendation'))
    headers.extend((f'Control recommendations ({" / ".join(control_arms)})', 'Usage'))
    lines = [
        f'# AI visibility for {_cell(discovery["product"])}', '',
        f'Source {label} `{value}`. Discovery model {_cell(discovery["model"])} '
        f'via {_cell(discovery["provider"])}.', '',
    ]
    if judge := discovery.get('fit_judge'):
        lines.extend([f'Fit judge {_cell(judge["model"])} via {_cell(judge["provider"])}. '
                      'Labels describe whether the recommendation satisfies the user requirements.', ''])
    lines.extend([
        'Ranks indicate a repository hit or a recommendation matched by alias. '
        'Usage scores are independent verifier outcomes for linked tasks.', '',
        '| ' + ' | '.join(headers) + ' |',
        '|---' * len(headers) + '|',
    ])
    for scenario_id in dict.fromkeys([*trials, *usage_cells]):
        scenario = trials.get(scenario_id, {})
        recall = scenario.get(('discovery', 'recall'), {})
        controls = ' / '.join(_recommendation(scenario.get(('control', arm), {}))
                              for arm in control_arms)
        question = recall.get('question') or next((row['question'] for (condition, _), row in scenario.items()
                                                    if condition == 'discovery'), '—')
        cells = [_cell(scenario_id), _cell(question), _recommendation(recall)]
        for arm in search_arms:
            row = scenario.get(('discovery', arm), {})
            cells.extend((_rank(row, 'retrieval_rank'), _recommendation(row)))
        cells.extend((controls, '<br>'.join(usage_cells.get(scenario_id, ['—']))))
        lines.append('| ' + ' | '.join(cells) + ' |')
    return '\n'.join(lines) + '\n'


def _require_matching_task_inputs(left: dict[str, Any], right: dict[str, Any], tasks: Iterable[str]) -> None:
    left_hashes, right_hashes = left.get('task_input_sha256', {}), right.get('task_input_sha256', {})
    for task in tasks:
        if task not in left_hashes or task not in right_hashes:
            raise ValueError(f'{task} lacks a shared task input fingerprint. Rerun visibility usage with '
                             'self-contained regular task files.')
        if left_hashes[task] != right_hashes[task]:
            raise ValueError(f'Control runs must use the same shared task inputs for {task}')


def qualify_usage(oracle: dict[str, Any], negative: dict[str, Any]) -> dict[str, bool]:
    """Require a scored pass for the oracle and a scored zero for the negative solution."""
    left, right = oracle.get('visibility'), negative.get('visibility')
    keys = ('product', 'phase', 'scenario_tasks')
    if not left or not right or source_identity(left) != source_identity(right) or any(
        left.get(key) != right.get(key) for key in keys
    ):
        raise ValueError('Control runs must use the same product snapshot, phase and scenario-task mapping')
    if len(oracle['harnesses']) != 1 or len(negative['harnesses']) != 1:
        raise ValueError('Each control artifact must contain one harness')
    if left.get('instruction_addon_sha256') != right.get('instruction_addon_sha256'):
        raise ValueError('Control runs must use the same task instruction')
    tasks = dict.fromkeys(left['scenario_tasks'].values())
    _require_matching_task_inputs(left, right, tasks)

    def valid(run: dict[str, Any], task: str, reward: int) -> bool:
        rows = [row for row in run['results'] if row['task'] == task]
        return bool(rows) and all(not is_errored(row) and row.get('returncode') != 124 and
                                  not any(row['metrics'].get(flag) for flag in
                                          ('dry_run', 'timed_out', 'task_budget_timeout')) and
                                  row.get('reward') == reward for row in rows)

    return {task: valid(oracle, task, 1) and valid(negative, task, 0) for task in tasks}
