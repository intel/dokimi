# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Command line entry point for product visibility experiments."""

from __future__ import annotations

import argparse
import hashlib
import sys
from collections import Counter
from dataclasses import replace
from functools import partial
from itertools import islice
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable

from dokimi import cli_flags, cli_output, visibility, visibility_workflow
from dokimi.artifacts import load_artifact, save_artifact, stamp, validate_artifact
from dokimi.cli_model_ref import add_model_flag
from dokimi.commands import visibility_review_run, visibility_score
from dokimi.commands._output import check_artifact_output, task_run_cost
from dokimi.commands.tasks_checkpoint import locked_run
from dokimi.commands.visibility_import import HOLDOUT_INTENTS, SPLIT_MANIFEST, import_queries
from dokimi.defaults import DEFAULT_GENERATOR_MODEL, DEFAULT_GENERATOR_PROVIDER
from dokimi.exit_codes import EXIT_FAILURE
from dokimi.files import InputError, read_json_input_bytes
from dokimi.llm import CALLER_CHOICES, ChatModel, ChatResponse, Invoker, LLM, resolve_model
from dokimi.spend import Spend, SpendCap


if TYPE_CHECKING:
    from dokimi.harnesses.tasks import TaskSpec
    from dokimi.scorecard.web import WebAnswer


def _publish(args: argparse.Namespace, payload: Any, *, failed: bool = False,
             cost: dict[str, Any] | None = None) -> None:
    cli_output.emit_leaf(args.cli_kind, payload, status='partial' if failed else 'complete', cost=cost)


def _publish_paid_failure(args: argparse.Namespace, exc: Exception, cost: dict[str, Any]) -> None:
    if args.json and cost['calls']:
        cli_output.emit(cli_output.write_failure_document(
            args.cli_kind, exc, cost, help_argv=cli_output.input_help_argv(args)))


def get_llm(provider: str, model: str) -> Invoker:
    return Invoker(LLM(model, provider=provider))


class _MeteredModel:
    """Record model usage before its caller parses the reply."""

    def __init__(self, model: ChatModel, spend: Spend):
        self.model, self.spend = model, spend

    def invoke(self, prompt: str, draw: int = 0, cache_if: Callable[[str], bool] | None = None) -> ChatResponse:
        reply = self.model.invoke(prompt, draw=draw, cache_if=cache_if)
        self.spend.add_call(getattr(reply, 'usage', None))
        return reply


def _collect(args: argparse.Namespace) -> dict[str, Any]:
    if (args.repo is None) == (args.documents is None):
        raise ValueError('Supply a Git checkout or --documents')
    if args.index and (args.repo is None or args.context != 'graph' or not args.revision):
        raise ValueError('--index requires a checkout, --context graph and its pinned --revision')
    if args.documents and args.revision:
        raise ValueError('--revision applies to a Git checkout')
    if args.documents:
        if args.output.resolve().is_relative_to(args.documents.resolve()):
            raise ValueError('Write the output outside the input documents')
        data = visibility.collect_documents(args.documents, args.max_files, args.context, max_lines=args.max_lines)
    else:
        from ._shared import code_index_for
        index = code_index_for(str(args.index)) if args.index else None
        data = visibility.collect(args.repo, args.revision or 'HEAD', args.max_files, args.context, index,
                                  max_lines=args.max_lines)
        if args.index:
            data['index_sha256'] = hashlib.sha256(args.index.read_bytes()).hexdigest()
    return data


def _generation_families(args: argparse.Namespace) -> tuple[list[str], str | None]:
    if args.query_families is None:
        return args.family, None
    path = args.query_families.resolve()
    artifacts = {path, (path.parent / HOLDOUT_INTENTS).resolve(), (path.parent / SPLIT_MANIFEST).resolve()}
    if args.output.resolve() in artifacts:
        raise ValueError('Output must differ from the query family plan, holdout and split manifest')
    if args.documents and path.is_relative_to(args.documents.resolve()):
        raise ValueError('Keep query artifacts outside the input documents')
    plan = load_artifact('visibility_query_families', path)
    if plan['product'] != args.product:
        raise ValueError('Query family plan and scenario products must match')
    if not plan['families']:
        raise ValueError('Query family plan has no development families')
    ranked = sorted(plan['families'], key=lambda family: (-family['requests'], family['name']))
    return [family['name'] for family in ranked[:args.count]], hashlib.sha256(path.read_bytes()).hexdigest()


def _user_requests(args: argparse.Namespace) -> tuple[dict[str, Any], str] | None:
    if args.user_requests is None:
        return None
    path = args.user_requests.resolve()
    if path == args.output.resolve():
        raise ValueError('Output must differ from the user requests')
    if args.documents and path.is_relative_to(args.documents.resolve()):
        raise ValueError('Keep user requests outside the input documents')
    if args.evidence_only:
        raise ValueError('--user-requests requires model generation')
    raw = path.read_bytes()
    return visibility_workflow.parse_requests(raw), hashlib.sha256(raw).hexdigest()


def _generate_drafts(args: argparse.Namespace, data: dict[str, Any], aliases: list[str],
                     quotas: dict[str, int], spend: Spend, intake: tuple[dict[str, Any], str] | None) -> None:
    evidence = {key: data[key] for key in ('evidence', 'edges')}
    model = _MeteredModel(get_llm(args.provider, args.model), spend)
    data.update(model=args.model, provider=args.provider)
    paths = {entry['path'] for entry in data['evidence']}
    try:
        count = args.count
        classification_chars = 0
        if intake:
            requests, digest = intake
            classification_chars = visibility_workflow.classify_requests(data, requests, digest, model)
            requests = visibility_workflow.request_generation_context(data, requests)
            if not requests:
                data['prompt_chars'] = classification_chars
                return
            if len(requests) > count:
                data['request_review']['not_drafted_due_to_count'] = len(requests) - count
                requests = dict(islice(requests.items(), count))
            count = len(requests)
            evidence['development_requests'] = requests
        prompt = visibility.prompt(args.product, aliases, count, evidence, quotas=quotas)
        if intake:
            prompt = (
                'Generate exactly one scenario per supplied development request. Set request_id to its key. '
                'Preserve the user outcome and all binding requirements in the discovery question, including '
                'explicit constraints supplied separately. Rephrase and anonymize as needed. Use the supplied '
                'precise references to ground the positive and change one requirement in the control. '
                'Check whether other documented routes still satisfy the control as written. '
                'Make the usage draft exercise the same requirements as the positive.\n'
                + prompt
            )
        response = model.invoke(prompt)
        data['prompt_chars'] = len(prompt) + classification_chars
        scenarios = visibility.parse_scenarios(response.content, aliases, paths, count)
        if intake:
            scenarios = visibility_workflow.order_request_drafts(scenarios, requests)
        _store_drafts(data, scenarios, quotas, from_requests=intake is not None)
    except ValueError as exc:
        reason = f'Invalid model-generated scenarios: {exc}'
        if args.json:
            cli_output.emit_leaf(args.cli_kind, None, status='failed', reason=reason,
                                 cost=cli_output.cost_from_spend(spend))
        else:
            print(reason, file=sys.stderr)
        raise SystemExit(EXIT_FAILURE) from exc


def _store_drafts(data: dict[str, Any], scenarios: list[Any], quotas: dict[str, int], *,
                  from_requests: bool) -> None:
    for scenario in scenarios:
        scenario.pop('scenario_id', None)
        scenario.pop('usage_task_id', None)
        if not quotas:
            scenario.pop('generation_family', None)
        if not from_requests:
            scenario.pop('request_id', None)
    data['scenarios'] = scenarios
    validate_artifact('visibility_scenarios', stamp('visibility_scenarios', data))
    visibility.validate_family_allocation(scenarios, quotas)
    for scenario_id, scenario in zip(visibility.scenario_ids(data), scenarios, strict=True):
        if 'evidence_refs' not in scenario or 'usage_draft' not in scenario:
            raise ValueError('Generated scenarios require evidence_refs and usage_draft')
        scenario['scenario_id'] = scenario_id
    visibility.validate_evidence_refs(data)


def generate(args: argparse.Namespace) -> None:
    spend = Spend()
    try:
        if not args.product.strip():
            raise ValueError('Product name is required')
        if any(not alias.strip() for alias in args.alias):
            raise ValueError('Product aliases must be nonempty')
        aliases = [args.product, *args.alias]
        visibility.validate_aliases(aliases)
        families, family_digest = _generation_families(args)
        quotas = visibility.family_quotas(families, args.count)
        intake = _user_requests(args)
        data = _collect(args)
        data['context'] = args.context
        if not data['evidence']:
            raise ValueError('No product evidence found')
        check_artifact_output(str(args.output))
        data.update(product=args.product, aliases=aliases, scenarios=[])
        if quotas:
            data['family_quotas'] = quotas
        if family_digest is not None:
            data['query_families_sha256'] = family_digest
        if not args.evidence_only:
            _generate_drafts(args, data, aliases, quotas, spend, intake)
        saved = save_artifact('visibility_scenarios', data, args.output)
    except (OSError, ValueError) as exc:
        error = InputError(str(exc))
        _publish_paid_failure(args, error, cli_output.cost_from_spend(spend))
        raise error from exc

    if args.json:
        _publish(args, saved, cost=cli_output.cost_from_spend(spend))
    elif intake:
        _print_request_summary(args, saved)


def _print_request_summary(args: argparse.Namespace, saved: dict[str, Any]) -> None:
    counts = Counter(row['applicability'] for row in saved['request_review']['results'])
    print(f"Saved {len(saved['scenarios'])} draft(s), {counts['unsupported']} unsupported and "
          f"{counts['unknown']} unknown request(s) to {args.output}")
    if skipped := saved['request_review'].get('not_drafted_due_to_count'):
        print(f'{skipped} supported request(s) left undrafted due to --count {args.count}')


def _search_config(args: argparse.Namespace, spend: Spend) -> tuple[Callable[[str], WebAnswer] | None, tuple[str, ...]]:
    from dokimi.scorecard.web import check_route, public_url, responses_search

    web = None
    if args.web_route:
        check_route(args.web_route)
        search = partial(responses_search, model=args.model, endpoint=args.web_route, key_env=args.web_key_env)
        web = partial(_metered_web_search, search, spend)
    target_urls = tuple(url.rstrip('/') for url in args.target_url)
    if target_urls and (not web or any(public_url(url) != url for url in target_urls)):
        raise ValueError('--target-url requires --web-route and public HTTP(S) URL prefixes')
    return web, target_urls


def run(args: argparse.Namespace) -> None:
    spend = Spend()
    try:
        if args.limit > 100:
            raise ValueError('Search limit cannot exceed 100')
        if args.scenarios.resolve() == args.output.resolve():
            raise ValueError('Output must differ from the scenario bundle')
        bundle = load_artifact('visibility_scenarios', args.scenarios)
        web, target_urls = _search_config(args, spend)
        check_artifact_output(str(args.output))
        fit_judge = None
        if args.fit_model is not None:
            if resolve_model(args.model, args.provider) == resolve_model(args.fit_model, args.fit_provider):
                raise ValueError('Use different model routes for --model and --judge')
            fit_judge = dict(model=args.fit_model, provider=args.fit_provider)
        model = _MeteredModel(get_llm(args.provider, args.model), spend)
        rows = visibility.run_discovery(bundle, args.target_repository, model,
                                        args.limit, web=web, target_urls=target_urls)
        if fit_judge:
            judge = _MeteredModel(get_llm(fit_judge['provider'], fit_judge['model']), spend)
            visibility_workflow.judge_fit(bundle, rows, judge)
        saved = save_artifact('visibility_discovery', dict(
            product=bundle['product'], **visibility.source_identity(bundle), aliases=bundle['aliases'],
            **({'target_repository': args.target_repository} if args.target_repository else {}),
            **({'target_urls': list(target_urls)} if web else {}),
            model=args.model, provider=args.provider,
            **(dict(fit_judge=fit_judge, scenarios_sha256=visibility_workflow.artifact_digest(bundle))
               if fit_judge else {}),
            limit=args.limit, results=rows,
        ), args.output)
    except (OSError, ValueError) as exc:
        error = InputError(str(exc))
        _publish_paid_failure(args, error, cli_output.cost_from_spend(spend))
        raise error from exc
    errors = sum('error' in row or 'fit_error' in row for row in rows)
    if args.json:
        _publish(args, saved, failed=bool(errors), cost=cli_output.cost_from_spend(spend))
        if errors:
            raise SystemExit(EXIT_FAILURE)
        return
    _print_discovery(args, rows, fit=fit_judge is not None)
    if errors:
        raise SystemExit(f'{errors} trial(s) failed. Partial results saved to {args.output}')


def _metered_web_search(search: Callable[[str], WebAnswer], spend: Spend, prompt: str) -> WebAnswer:
    answer = search(prompt)
    for _ in range(answer.calls):
        spend.add_call(None)
    return answer


def _print_discovery(args: argparse.Namespace, rows: list[dict[str, Any]], *, fit: bool = False) -> None:
    for arm in dict.fromkeys(row['arm'] for row in rows):
        complete = [row for row in rows if row['arm'] == arm and 'recommendation_rank' in row]
        positives = [row for row in complete if row['condition'] == 'discovery']
        controls = [row for row in complete if row['condition'] == 'control']
        print(f'{arm}: recommended on {sum(row["recommendation_rank"] is not None for row in positives)}'
              f'/{len(positives)} discovery and '
              f'{sum(row["recommendation_rank"] is not None for row in controls)}/{len(controls)} controls')
        if fit:
            for condition, trials in (('discovery', positives), ('control', controls)):
                fit_counts = Counter(row.get('recommendation_fit', {}).get('status', 'error') for row in trials)
                counts = ', '.join(f'{status}={count}' for status, count in sorted(fit_counts.items()))
                print(f'{arm} {condition} recommendation fit {counts or "no completed answers"}')
    searched = [row for row in rows if row['arm'] == 'github' and
                row['condition'] == 'discovery' and 'retrieval_rank' in row]
    if args.target_repository:
        print(f'github: retrieved on {sum(row["retrieval_rank"] is not None for row in searched)}'
              f'/{len(searched)} discovery queries')


def _task_specs(args: argparse.Namespace, task_ids: Iterable[str]) -> tuple[list[TaskSpec], str | None]:
    from dokimi.harnesses import load_task

    addon = None
    if args.instruction_addon:
        kind = args.harness.split(':', 1)[0]
        reads_prompt = kind == 'command' and '{prompt_quoted}' in args.harness
        if kind not in {'docker-claude', 'docker-claude-host'} and not reads_prompt:
            raise ValueError('--instruction-addon requires a docker-claude harness or a command harness with {prompt_quoted}')
        addon = args.instruction_addon.read_text(encoding='utf-8').strip()
        if not addon:
            raise ValueError('Instruction add-on is empty')
    root = args.tasks_root.resolve(strict=True)
    tasks = []
    for task_id in dict.fromkeys(task_ids):
        path = (root / task_id).resolve()
        if path.parent != root or path.name != task_id:
            raise ValueError(f'Usage task must be a named directory under --tasks-root: {task_id}')
        task = load_task(path)
        if addon:
            task = replace(task, instruction=f'{task.instruction.rstrip()}\n\n{addon}\n')
        tasks.append(task)
    return tasks, addon


def _record_journey(row: dict[str, Any]) -> None:
    try:
        directory = row.get('output_dir')
        if not directory:
            raise ValueError('Harness returned no trial output directory')
        observation = load_artifact('visibility_journey', Path(directory) / 'visibility-journey.json')
        row['metrics']['visibility_journey'] = {key: observation[key] for key in ('retrieved', 'used')}
    except ValueError as exc:
        message = f'Invalid visibility journey record: {exc}'
        if not row['passed']:
            row['metrics']['visibility_journey_error'] = message
        else:
            row['metrics']['error'] = message
            row['passed'] = False


def _record_verifier_results(output: dict[str, Any], *, journey: bool = False) -> None:
    from dokimi.harnesses.runner import is_errored, summarize_task_results

    for row in output['results']:
        if row['reward'] is None and not is_errored(row):
            row['metrics']['error'] = 'Harness returned no verifier verdict'
            row['passed'] = False
        if row.get('output_dir') and not is_errored(row):
            marker = Path(row['output_dir']) / 'visibility-stage.txt'
            if marker.is_file():
                with marker.open(encoding='utf-8', errors='replace') as handle:
                    stage = handle.read(32).strip()
                if stage in {'install', 'import', 'verify', 'complete'}:
                    row['metrics']['visibility_stage'] = stage
        if journey and not is_errored(row):
            _record_journey(row)
    output['summary'] = summarize_task_results(output['results'])


def _usage_context(bundle: dict[str, Any], links: dict[str, str], addon: str | None,
                   args: argparse.Namespace) -> dict[str, Any]:
    context = dict(product=bundle['product'], **visibility.source_identity(bundle), scenario_tasks=links)
    if args.journey:
        context['journey'] = True
    if args.phase:
        context['phase'] = args.phase
    if args.arm:
        context['arm'] = args.arm
    if addon:
        context['instruction_addon_sha256'] = hashlib.sha256(addon.encode('utf-8', errors='surrogatepass')).hexdigest()
    return context


def _usage_work_root(args: argparse.Namespace) -> Path:
    if args.journey and not args.harness.startswith('command:'):
        raise ValueError('--journey requires a command harness')
    return args.output.parent / f'{args.output.name}.work'


def usage(args: argparse.Namespace) -> None:
    from dokimi.harnesses import PreflightError, TaskSuiteRunner
    from dokimi.harnesses.runner import is_errored
    from dokimi.harnesses.task_identity import shared_task_digest
    from dokimi.report.task_runs_report import render_task_runs_report
    from dokimi.report.visibility_report import render_usage_journey

    cost = cli_output.cost_of()
    try:
        report = args.output.with_suffix('.md') if args.output.suffix != '.md' else args.output.with_suffix('.report.md')
        if args.scenarios.resolve() in {args.output.resolve(), report.resolve()}:
            raise ValueError('Outputs must differ from the scenario bundle')
        bundle = load_artifact('visibility_scenarios', args.scenarios)
        links = {
            scenario_id: scenario['usage_task_id']
            for scenario_id, scenario in zip(visibility.scenario_ids(bundle), bundle['scenarios'], strict=True)
            if 'usage_task_id' in scenario
        }
        if not links:
            raise ValueError('No usage tasks linked. Add usage_task_id to the scenarios to run.')
        tasks, addon = _task_specs(args, links.values())
        check_artifact_output(str(args.output))
        check_artifact_output(str(report), replace_read_only=False)
        context = _usage_context(bundle, links, addon, args)
        context['task_input_sha256'] = {task.name: digest for task in tasks
                                        if (digest := shared_task_digest(task)) is not None}
        work_root = _usage_work_root(args)
        with locked_run(work_root, description='visibility output'):
            output = TaskSuiteRunner(
                tasks=tasks, harnesses=[args.harness], model=args.model,
                output_root=work_root, dry_run=args.dry_run, repeats=args.repeats,
            ).run()
            if not args.dry_run:
                cost = task_run_cost(output, command_template=None)
                _record_verifier_results(output, journey=args.journey)
            output['visibility'] = context
            saved = save_artifact('task_runs', output, args.output)
            report.write_text(render_task_runs_report(output) + render_usage_journey(output),
                              encoding='utf-8', errors='replace')
    except (OSError, ValueError, PreflightError) as exc:
        error = InputError(str(exc))
        _publish_paid_failure(args, error, cost)
        raise error from exc
    failed = any(is_errored(row) for row in output['results'])
    if args.json:
        _publish(args, saved, failed=failed, cost=cost)
    else:
        _print_usage(args, output, len(links))
    if failed:
        message = 'One or more task trials failed to produce a verifier verdict'
        if args.journey:
            message += ' or journey record'
        raise SystemExit(EXIT_FAILURE if args.json else message)


def _print_usage(args: argparse.Namespace, output: dict[str, Any], link_count: int) -> None:
    print(f'Saved {len(output["results"])} task trial(s) for {link_count} linked scenario(s) to {args.output}')
    stages = Counter(row['metrics']['visibility_stage'] for row in output['results']
                     if 'visibility_stage' in row['metrics'])
    if stages:
        print('Verifier stages reached ' + ', '.join(f'{stage}={count}' for stage, count in sorted(stages.items())))


def report(args: argparse.Namespace) -> None:
    from dokimi.report.visibility_report import render_visibility_report

    try:
        inputs = [args.discovery, *args.usage]
        if args.output.resolve() in {path.resolve() for path in inputs}:
            raise ValueError('Report output must differ from its input artifacts')
        discovery = load_artifact('visibility_discovery', args.discovery)
        usage_runs = [load_artifact('task_runs', path) for path in args.usage]
        markdown = render_visibility_report(discovery, usage_runs)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(markdown, encoding='utf-8', errors='replace')
    except (OSError, ValueError) as exc:
        raise InputError(str(exc)) from exc
    if args.json:
        _publish(args, {'output': str(args.output), 'markdown': markdown})
    else:
        print(f'Saved visibility report to {args.output}')


def _second_judge(args: argparse.Namespace, spend: Spend) -> ChatModel | None:
    if args.second_model is None:
        return None
    if resolve_model(args.model, args.provider) == resolve_model(args.second_model, args.second_provider):
        raise ValueError('Use different model routes for --model and --judge')
    return _MeteredModel(get_llm(args.second_provider, args.second_model), spend)


def _bounded_scenario_review(args: argparse.Namespace, bundle: dict[str, Any], reference: dict[str, Any],
                             reference_raw: bytes, spend: SpendCap
                             ) -> tuple[dict[str, Any], visibility_review_run.ReviewResult] | None:
    from dokimi.visibility_review import (
        combine_scenario_reviews, parse_scenario_review, scenario_review_inputs, scenario_review_report,
    )

    paths = [args.scenarios, args.intents]
    visibility_score.guard_output(args.output, paths)
    intents, supported, prompts = scenario_review_inputs(bundle, reference)
    parse = partial(parse_scenario_review, intent_ids=set(intents))
    trials: list[visibility_review_run.Trial] = [(key, prompt, parse) for key, prompt in prompts]
    with visibility_review_run.run_review(args, trials, (bundle, reference), [*paths, args.output], spend) as result:
        if result is None:
            return None
        rows = [dict(scenario_id=key, **(combine_scenario_reviews(first, other) if other is not None else first))
                for key, (first, other) in result.verdicts.items()]
        output = scenario_review_report(bundle, reference, rows, intents, supported, paired=args.second_model is not None)
        output['review_run'] = result.metadata
        return _save_scenario_review(args, output, reference_raw, bundle), result


def _save_scenario_review(args: argparse.Namespace, output: dict[str, Any], reference_raw: bytes,
                          bundle: dict[str, Any]) -> dict[str, Any]:
    if args.second_model is not None:
        output['second_judge'] = dict(model=args.second_model, provider=args.second_provider)
    output.update(model=args.model, provider=args.provider,
                  reference_sha256=hashlib.sha256(reference_raw).hexdigest(),
                  scenarios_sha256=visibility_workflow.artifact_digest(bundle))
    return save_artifact('visibility_review', output, args.output)


def review(args: argparse.Namespace) -> None:
    from dokimi.visibility_review import review_scenarios

    spend = SpendCap(args.max_usd, max_calls=args.max_calls)
    try:
        if args.output.resolve() in {args.scenarios.resolve(), args.intents.resolve()}:
            raise ValueError('Review output must differ from its inputs')
        bundle = load_artifact('visibility_scenarios', args.scenarios)
        reference_raw, reference = read_json_input_bytes(args.intents)
        if not isinstance(reference, dict):
            raise InputError('Expected a visibility reference object')
        validate_artifact('visibility_intents', reference)
        result = None
        if visibility_review_run.bounded(args):
            bounded = _bounded_scenario_review(args, bundle, reference, reference_raw, spend)
            if bounded is None:
                return
            saved, result = bounded
        else:
            check_artifact_output(str(args.output))
            second = _second_judge(args, spend)
            model = _MeteredModel(get_llm(args.provider, args.model), spend)
            output = review_scenarios(bundle, reference, model, second=second)
            saved = _save_scenario_review(args, output, reference_raw, bundle)
    except (OSError, ValueError) as exc:
        error = InputError(str(exc))
        _publish_paid_failure(args, error, cli_output.cost_from_spend(spend, cap_usd=args.max_usd))
        raise error from exc
    summary = saved['summary']
    if result is not None:
        visibility_review_run.finish_budget_stop(args, result, saved)
    if args.json:
        _publish(args, saved, failed=bool(summary['errors']), cost=cli_output.cost_from_spend(spend, cap_usd=args.max_usd))
    else:
        coverage = summary['coverage']
        coverage_text = 'intent coverage not measured' if coverage is None else f'intent coverage {coverage:.0%}'
        match = summary['intent_match_coverage']
        match_text = '' if match is None else f', grounded intent matches {match:.0%}'
        print(f"{summary['question_pass']}/{summary['reviewed']} reviewed questions passed, "
              f"{coverage_text}{match_text}. Saved {args.output}")
        if 'disputed_questions' in summary:
            print(f"Judge disagreements on {summary['disputed_questions']} questions "
                  f"and {summary['disputed_usage']} usage drafts")
    if summary['errors']:
        raise SystemExit(EXIT_FAILURE if args.json else
                         f"{summary['errors']} review(s) failed. Partial results saved to {args.output}")


def repair_controls(args: argparse.Namespace) -> None:
    from dokimi.scorecard.choice import model_route

    spend = Spend()
    try:
        inputs = [args.scenarios, args.review, *([args.discovery] if args.discovery else [])]
        if args.output.resolve() in {path.resolve() for path in inputs}:
            raise ValueError('Repair output must differ from its inputs')
        bundle = load_artifact('visibility_scenarios', args.scenarios)
        review_data = load_artifact('visibility_review', args.review)
        discovery = load_artifact('visibility_discovery', args.discovery) if args.discovery else None
        check_artifact_output(str(args.output))

        def repair(prompt: str) -> str:
            return _MeteredModel(get_llm(args.provider, args.model), spend).invoke(prompt).content

        if args.audit_model and model_route(args.provider, args.model) == model_route(
            args.audit_provider, args.audit_model,
        ):
            raise ValueError('The control auditor must use a different model route from the repair generator')
        originals = bundle['scenarios']
        changed = visibility_workflow.repair_controls(bundle, review_data, repair, discovery=discovery)
        audit = None
        if args.audit_model:
            def judge(prompt: str) -> str:
                return _MeteredModel(get_llm(args.audit_provider, args.audit_model), spend).invoke(prompt).content

            audit = visibility_workflow.audit_control_repairs(bundle, originals, changed, judge)
            changed = [row['scenario_id'] for row in audit if row['verdict'] == 'confirmed']
        bundle['control_repair'] = dict(scenario_ids=changed, model=args.model, provider=args.provider,
                                        review_sha256=visibility_workflow.artifact_digest(review_data))
        if audit is not None:
            bundle['control_repair']['audit'] = dict(model=args.audit_model, provider=args.audit_provider, results=audit)
        if discovery is not None:
            bundle['control_repair']['discovery_sha256'] = visibility_workflow.artifact_digest(discovery)
        saved = save_artifact('visibility_scenarios', bundle, args.output)
    except (OSError, ValueError) as exc:
        error = InputError(str(exc))
        _publish_paid_failure(args, error, cli_output.cost_from_spend(spend))
        raise error from exc
    if args.json:
        _publish(args, saved, cost=cli_output.cost_from_spend(spend))
    else:
        _print_control_repairs(args.output, len(changed), audit)


def _print_control_repairs(output: Path, confirmed: int, audit: list[dict[str, Any]] | None) -> None:
    print(f'Saved {confirmed} repaired control(s) to {output}')
    if audit is not None:
        print(f'Audit held {len(audit) - confirmed} proposed replacement(s)')


def qualify(args: argparse.Namespace) -> None:
    from dokimi.report.visibility_report import qualify_usage

    try:
        outcomes = qualify_usage(load_artifact('task_runs', args.oracle), load_artifact('task_runs', args.negative))
    except (OSError, ValueError) as exc:
        raise InputError(str(exc)) from exc
    failed = not all(outcomes.values())
    if args.json:
        cli_output.emit_leaf(args.cli_kind, {'qualified': outcomes}, status='failed' if failed else 'complete')
    else:
        for task, passed in outcomes.items():
            print(f"{task} {'qualified' if passed else 'failed to qualify'}")
    if failed:
        raise SystemExit(EXIT_FAILURE)


def _leaf(parser: argparse.ArgumentParser, name: str, handler: Callable[[argparse.Namespace], None]) -> None:
    cli_flags.add(parser, 'output', '--json', action='store_true', help='Print cli_output.v1 on stdout')
    parser.set_defaults(func=handler, emits_cli_output=True, cli_kind=f'visibility {name}')


def register(sub: argparse._SubParsersAction, positive_int: Callable[[str], int]) -> None:
    parser = sub.add_parser('visibility', help='Generate and measure product visibility scenarios')
    actions = parser.add_subparsers(dest='visibility_cmd', required=True)
    visibility_score.register(actions)
    import_parser = actions.add_parser('import-queries', help='Split annotated user requests into a family plan and held-out intents')
    import_parser.add_argument('requests', type=Path, help='JSONL of anonymized and annotated user requests')
    import_parser.add_argument('--product', required=True, help='Product name')
    import_parser.add_argument('--source', required=True, help='Non-sensitive source label for the export')
    import_parser.add_argument('--holdout-percent', type=positive_int, help='Approximate percentage of intents to hold out (default 30 for a new split)')
    import_parser.add_argument('--split-by-family', action='store_true', default=None,
                               help='Keep each supported family with two or more intents in both splits')
    import_parser.add_argument('--write-manifest', type=Path, help='Publish a private immutable split manifest')
    import_parser.add_argument('--reuse-manifest', type=Path, help='Replay the split from a private manifest')
    import_parser.add_argument('--new-intents', choices=('quarantine', 'development', 'reject'),
                               help='Partition policy for new intents during replay (default quarantine)')
    import_parser.add_argument('--market', help='Market identifier bound to the split lineage')
    import_parser.add_argument('--lineage', help='Explicit identifier for a new split lineage')
    import_parser.add_argument('--fixed-weights', action='store_true', default=None,
                               help='Use baseline weights on all reference revisions')
    import_parser.add_argument('--out-dir', required=True, type=Path, help='New directory for both artifacts')
    _leaf(import_parser, 'import-queries', import_queries)

    command = actions.add_parser('generate', help='Generate scenarios from product evidence')
    command.add_argument('repo', nargs='?', type=Path, help='Local Git repository')
    command.add_argument('--documents', type=Path, help='Directory of frozen product documentation and specs')
    command.add_argument('--context', choices=['overview', 'docs', 'graph'], default='graph', help='Product evidence to include')
    command.add_argument('--index', type=Path, help='Optional SCIP index of the pinned Git revision')
    command.add_argument('--product', required=True, help='Product name')
    command.add_argument('--alias', action='append', default=[], help='Brand, package or import alias to exclude')
    command.add_argument('--revision', help='Git revision to pin (defaults to HEAD)')
    command.add_argument('--max-files', type=positive_int, default=24, help='Maximum initial source files')
    command.add_argument('--max-lines', type=positive_int, default=160, help='Source lines per document or example')
    command.add_argument('--count', type=positive_int, default=4, help='Scenario count, or maximum drafts with --user-requests')
    family = command.add_mutually_exclusive_group()
    family.add_argument('--family', action='append', default=[], help='User problem family to sample (repeatable)')
    family.add_argument('--query-families', type=Path, help='Development family plan from visibility import-queries')
    family.add_argument('--user-requests', type=Path, help='JSONL of anonymized development requests')
    add_model_flag(
        command, '--model', dest='model', provider_dest='provider', providers=CALLER_CHOICES,
        default_model=DEFAULT_GENERATOR_MODEL, default_provider=DEFAULT_GENERATOR_PROVIDER,
        help='LLM provider and model',
    )
    cli_flags.add(command, 'output', '--out', dest='output', required=True, type=Path, help='Output JSON artifact')
    command.add_argument('--evidence-only', action='store_true', help='Collect evidence without calling a model')
    _leaf(command, 'generate', generate)

    experiment = actions.add_parser('run', help='Measure model recall and optional search-assisted discovery')
    experiment.add_argument('scenarios', type=Path, help='Scenario bundle from visibility generate')
    experiment.add_argument('--target-repository', help='Optional GitHub OWNER/NAME for the search arm')
    add_model_flag(
        experiment, '--model', dest='model', provider_dest='provider', providers=CALLER_CHOICES,
        default_model=DEFAULT_GENERATOR_MODEL, default_provider=DEFAULT_GENERATOR_PROVIDER,
        help='LLM provider and model',
    )
    add_model_flag(
        experiment, '--judge', dest='fit_model', provider_dest='fit_provider', providers=CALLER_CHOICES,
        default_model=None, default_provider=DEFAULT_GENERATOR_PROVIDER,
        help='Independent model for recommendation fit against product evidence',
    )
    experiment.add_argument('--web-route', help='HTTPS Responses endpoint for the web-search arm')
    experiment.add_argument('--web-key-env', default='OPENAI_API_KEY', help='Variable holding the route credential')
    experiment.add_argument('--target-url', action='append', default=[], help='Product website URL prefix for retrieval rank')
    experiment.add_argument('--limit', type=positive_int, default=10, help='GitHub results per query')
    cli_flags.add(experiment, 'output', '--out', dest='output', required=True, type=Path, help='Output JSON artifact')
    _leaf(experiment, 'run', run)

    usage_parser = actions.add_parser('usage', help='Run executable tasks linked from the scenario bundle')
    usage_parser.add_argument('scenarios', type=Path, help='Scenario bundle from visibility generate')
    usage_parser.add_argument('--tasks-root', required=True, type=Path, help='External task directory')
    usage_parser.add_argument('--harness', required=True, help='Task harness ID, such as docker-oracle')
    usage_parser.add_argument('--arm', help='Label this instruction or environment variant')
    usage_parser.add_argument('--instruction-addon', type=Path,
                              help='Append text to instructions in a prompt-aware harness')
    usage_parser.add_argument('--phase', choices=['preinstalled', 'clean-install'],
                              help='Record the task environment in reports')
    usage_parser.add_argument('--model', help='Model reference passed to the harness')
    cli_flags.add(usage_parser, 'reps', '--reps', dest='repeats', type=positive_int, default=1, help='Trials per task')
    usage_parser.add_argument('--journey', action='store_true', help='Record same-trial product retrieval and use from a command harness')
    usage_parser.add_argument('--dry-run', action='store_true', help='Plan task trials without invoking agents')
    cli_flags.add(usage_parser, 'output', '--out', dest='output', required=True, type=Path, help='Task run artifact')
    _leaf(usage_parser, 'usage', usage)

    review_parser = actions.add_parser('review', help='Review questions and measure independent intent coverage')
    review_parser.add_argument('scenarios', type=Path, help='Scenario bundle from visibility generate')
    review_parser.add_argument('--intents', required=True, type=Path, help='Independent reference user problems')
    add_model_flag(
        review_parser, '--model', dest='model', provider_dest='provider', providers=CALLER_CHOICES,
        default_model=DEFAULT_GENERATOR_MODEL, default_provider=DEFAULT_GENERATOR_PROVIDER,
        help='LLM provider and model',
    )
    add_model_flag(
        review_parser, '--judge', dest='second_model', provider_dest='second_provider', providers=CALLER_CHOICES,
        default_model=None, default_provider=DEFAULT_GENERATOR_PROVIDER,
        help='Optional second judge for independent confirmation',
    )
    cli_flags.add(review_parser, 'output', '--out', dest='output', required=True, type=Path, help='Output JSON artifact')
    visibility_review_run.add_options(review_parser)
    _leaf(review_parser, 'review', review)

    repair = actions.add_parser('repair-controls', help='Replace failed controls from a current scenario review')
    repair.add_argument('scenarios', type=Path, help='Scenario bundle from visibility generate')
    repair.add_argument('--review', required=True, type=Path, help='Review of the same scenario bundle')
    repair.add_argument('--discovery', type=Path, help='Include controls with full fit in a matching discovery run')
    add_model_flag(
        repair, '--model', dest='model', provider_dest='provider', providers=CALLER_CHOICES,
        default_model=DEFAULT_GENERATOR_MODEL, default_provider=DEFAULT_GENERATOR_PROVIDER,
        help='LLM provider and model',
    )
    add_model_flag(
        repair, '--judge', dest='audit_model', provider_dest='audit_provider', providers=CALLER_CHOICES,
        default_model=None, default_provider=DEFAULT_GENERATOR_PROVIDER,
        help='Independently audit repairs and apply only confirmed replacements',
    )
    cli_flags.add(repair, 'output', '--out', dest='output', required=True, type=Path, help='Repaired scenario artifact')
    _leaf(repair, 'repair-controls', repair_controls)

    question_parser = actions.add_parser('review-questions', help='Review standalone discovery questions')
    question_parser.add_argument('questions', type=Path, help='Standalone question artifact')
    question_parser.add_argument('--intents', required=True, type=Path, help='Independent reference user problems')
    question_parser.add_argument('--export-decisions', dest='decisions_out', type=Path, help='Write restricted final decisions as JSONL')
    add_model_flag(
        question_parser, '--model', dest='model', provider_dest='provider', providers=CALLER_CHOICES,
        default_model=DEFAULT_GENERATOR_MODEL, default_provider=DEFAULT_GENERATOR_PROVIDER,
        help='LLM provider and model',
    )
    add_model_flag(
        question_parser, '--judge', dest='second_model', provider_dest='second_provider', providers=CALLER_CHOICES,
        default_model=None, default_provider=DEFAULT_GENERATOR_PROVIDER,
        help='Optional second judge for independent confirmation',
    )
    cli_flags.add(question_parser, 'output', '--out', dest='output', required=True, type=Path, help='Output JSON artifact')
    visibility_review_run.add_options(question_parser)
    _leaf(question_parser, 'review-questions', visibility_review_run.review_questions)

    qualify_parser = actions.add_parser('qualify', help='Check oracle and negative solution verdicts')
    qualify_parser.add_argument('--oracle', required=True, type=Path, help='Oracle task run artifact')
    qualify_parser.add_argument('--negative', required=True, type=Path, help='Negative solution task run artifact')
    _leaf(qualify_parser, 'qualify', qualify)

    report_parser = actions.add_parser('report', help='Join discovery and executable task outcomes')
    report_parser.add_argument('discovery', type=Path, help='Discovery artifact from visibility run')
    report_parser.add_argument('--usage', type=Path, action='append', required=True, help='Task run artifact (repeatable)')
    cli_flags.add(report_parser, 'output', '--out', dest='output', type=Path, required=True, help='Markdown report')
    _leaf(report_parser, 'report', report)
