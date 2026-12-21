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
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, Callable, Iterable

from dokimi import cli_flags, cli_output, visibility
from dokimi.artifacts import load_artifact, save_artifact, stamp, validate_artifact
from dokimi.cli_model_ref import add_model_flag
from dokimi.commands._output import check_artifact_output, task_run_cost
from dokimi.commands.tasks_checkpoint import locked_run
from dokimi.defaults import DEFAULT_GENERATOR_MODEL, DEFAULT_GENERATOR_PROVIDER
from dokimi.exit_codes import EXIT_FAILURE
from dokimi.files import InputError
from dokimi.llm import CALLER_CHOICES, ChatModel, ChatResponse, Invoker, LLM, resolve_model
from dokimi.spend import Spend


if TYPE_CHECKING:
    from dokimi.harnesses.tasks import TaskSpec
    from dokimi.scorecard.web import WebAnswer


_QUERY_FAMILIES = 'query-families.json'
_HOLDOUT_INTENTS = 'holdout-intents.json'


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


def import_queries(args: argparse.Namespace) -> None:
    from dokimi.visibility_queries import prepare_queries

    try:
        plan, holdout = prepare_queries(args.requests.read_bytes(), args.product, args.source, args.holdout_percent,
                                        split_by_family=args.split_by_family)
        output = args.out_dir.resolve()
        if output.exists():
            raise ValueError('--out-dir must be a new directory')
        output.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix='.visibility-import-', dir=output.parent) as tmp:
            staged = Path(tmp) / output.name
            staged.mkdir(mode=0o700)
            saved = save_artifact('visibility_query_families', plan, staged / _QUERY_FAMILIES)
            save_artifact('visibility_intents', holdout, staged / _HOLDOUT_INTENTS)
            staged.rename(output)
    except (OSError, ValueError) as exc:
        raise InputError(str(exc)) from exc
    if args.json:
        _publish(args, saved)
    else:
        print(f'Saved {len(plan["families"])} development families and '
              f'{len(holdout["intents"])} held-out intents to {output} '
              f'({plan["actual_holdout_percent"]:.1f}% held out, requested {plan["holdout_percent"]}%)')


def _generation_families(args: argparse.Namespace) -> tuple[list[str], str | None]:
    if args.query_families is None:
        return args.family, None
    path = args.query_families.resolve()
    if args.output.resolve() in {path, (path.parent / _HOLDOUT_INTENTS).resolve()}:
        raise ValueError('Output must differ from the query family plan and its holdout')
    if args.documents and path.is_relative_to(args.documents.resolve()):
        raise ValueError('Keep query artifacts outside the input documents')
    plan = load_artifact('visibility_query_families', path)
    if plan['product'] != args.product:
        raise ValueError('Query family plan and scenario products must match')
    ranked = sorted(plan['families'], key=lambda family: (-family['requests'], family['name']))
    return [family['name'] for family in ranked[:args.count]], hashlib.sha256(path.read_bytes()).hexdigest()


def _generate_drafts(args: argparse.Namespace, data: dict[str, Any], aliases: list[str],
                     quotas: dict[str, int], spend: Spend) -> None:
    evidence = {key: data[key] for key in ('evidence', 'edges')}
    prompt = visibility.prompt(args.product, aliases, args.count, evidence, quotas=quotas)
    response = _MeteredModel(get_llm(args.provider, args.model), spend).invoke(prompt)
    data.update(prompt_chars=len(prompt), model=args.model, provider=args.provider)
    paths = {entry['path'] for entry in data['evidence']}
    try:
        scenarios = visibility.parse_scenarios(response.content, aliases, paths, args.count)
        for scenario in scenarios:
            scenario.pop('scenario_id', None)
            scenario.pop('usage_task_id', None)
            if not quotas:
                scenario.pop('generation_family', None)
        data['scenarios'] = scenarios
        validate_artifact('visibility_scenarios', stamp('visibility_scenarios', data))
        visibility.validate_family_allocation(scenarios, quotas)
        for scenario_id, scenario in zip(visibility.scenario_ids(data), scenarios, strict=True):
            if 'evidence_refs' not in scenario or 'usage_draft' not in scenario:
                raise ValueError('Generated scenarios require evidence_refs and usage_draft')
            scenario['scenario_id'] = scenario_id
        visibility.validate_evidence_refs(data)
    except ValueError as exc:
        reason = f'Invalid model-generated scenarios: {exc}'
        if args.json:
            cli_output.emit_leaf(args.cli_kind, None, status='failed', reason=reason,
                                 cost=cli_output.cost_from_spend(spend))
        else:
            print(reason, file=sys.stderr)
        raise SystemExit(EXIT_FAILURE) from exc


def generate(args: argparse.Namespace) -> None:
    spend = Spend()
    try:
        if not args.product.strip():
            raise ValueError('Product name is required')
        if any(not alias.strip() for alias in args.alias):
            raise ValueError('Product aliases must be nonempty')
        aliases = [args.product, *args.alias]
        families, family_digest = _generation_families(args)
        quotas = visibility.family_quotas(families, args.count)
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
            _generate_drafts(args, data, aliases, quotas, spend)
        saved = save_artifact('visibility_scenarios', data, args.output)
    except (OSError, ValueError) as exc:
        error = InputError(str(exc))
        _publish_paid_failure(args, error, cli_output.cost_from_spend(spend))
        raise error from exc

    if args.json:
        _publish(args, saved, cost=cli_output.cost_from_spend(spend))


def run(args: argparse.Namespace) -> None:
    from dokimi.scorecard.web import check_route, public_url, responses_search

    spend = Spend()
    try:
        if args.limit > 100:
            raise ValueError('Search limit cannot exceed 100')
        if args.scenarios.resolve() == args.output.resolve():
            raise ValueError('Output must differ from the scenario bundle')
        bundle = load_artifact('visibility_scenarios', args.scenarios)
        web = None
        if args.web_route:
            check_route(args.web_route)
            search = partial(responses_search, model=args.model, endpoint=args.web_route, key_env=args.web_key_env)
            web = partial(_metered_web_search, search, spend)
        target_urls = tuple(url.rstrip('/') for url in args.target_url)
        if target_urls and (not web or any(public_url(url) != url for url in target_urls)):
            raise ValueError('--target-url requires --web-route and public HTTP(S) URL prefixes')
        check_artifact_output(str(args.output))
        model = _MeteredModel(get_llm(args.provider, args.model), spend)
        rows = visibility.run_discovery(bundle, args.target_repository, model,
                                        args.limit, web=web, target_urls=target_urls)
        saved = save_artifact('visibility_discovery', dict(
            product=bundle['product'], **visibility.source_identity(bundle), aliases=bundle['aliases'],
            **({'target_repository': args.target_repository} if args.target_repository else {}),
            **({'target_urls': list(target_urls)} if web else {}),
            model=args.model, provider=args.provider,
            limit=args.limit, results=rows,
        ), args.output)
    except (OSError, ValueError) as exc:
        error = InputError(str(exc))
        _publish_paid_failure(args, error, cli_output.cost_from_spend(spend))
        raise error from exc
    errors = sum('error' in row for row in rows)
    if args.json:
        _publish(args, saved, failed=bool(errors), cost=cli_output.cost_from_spend(spend))
        if errors:
            raise SystemExit(EXIT_FAILURE)
        return
    _print_discovery(args, rows)
    if errors:
        raise SystemExit(f'{errors} trial(s) failed. Partial results saved to {args.output}')


def _metered_web_search(search: Callable[[str], WebAnswer], spend: Spend, prompt: str) -> WebAnswer:
    answer = search(prompt)
    for _ in range(answer.calls):
        spend.add_call(None)
    return answer


def _print_discovery(args: argparse.Namespace, rows: list[dict[str, Any]]) -> None:
    for arm in dict.fromkeys(row['arm'] for row in rows):
        complete = [row for row in rows if row['arm'] == arm and 'recommendation_rank' in row]
        positives = [row for row in complete if row['condition'] == 'discovery']
        controls = [row for row in complete if row['condition'] == 'control']
        print(f'{arm}: recommended on {sum(row["recommendation_rank"] is not None for row in positives)}'
              f'/{len(positives)} discovery and '
              f'{sum(row["recommendation_rank"] is not None for row in controls)}/{len(controls)} controls')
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


def review(args: argparse.Namespace) -> None:
    from dokimi.visibility_review import review_scenarios

    spend = Spend()
    try:
        if args.output.resolve() in {args.scenarios.resolve(), args.intents.resolve()}:
            raise ValueError('Review output must differ from its inputs')
        bundle = load_artifact('visibility_scenarios', args.scenarios)
        reference = load_artifact('visibility_intents', args.intents)
        check_artifact_output(str(args.output))
        second = _second_judge(args, spend)
        model = _MeteredModel(get_llm(args.provider, args.model), spend)
        output = review_scenarios(bundle, reference, model, second=second)
        if second is not None:
            output['second_judge'] = dict(model=args.second_model, provider=args.second_provider)
        output.update(model=args.model, provider=args.provider,
                      reference_sha256=hashlib.sha256(args.intents.read_bytes()).hexdigest())
        saved = save_artifact('visibility_review', output, args.output)
    except (OSError, ValueError) as exc:
        error = InputError(str(exc))
        _publish_paid_failure(args, error, cli_output.cost_from_spend(spend))
        raise error from exc
    summary = output['summary']
    if args.json:
        _publish(args, saved, failed=bool(summary['errors']), cost=cli_output.cost_from_spend(spend))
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
    import_parser = actions.add_parser('import-queries', help='Split annotated user requests into a family plan and held-out intents')
    import_parser.add_argument('requests', type=Path, help='JSONL of anonymized and annotated user requests')
    import_parser.add_argument('--product', required=True, help='Product name')
    import_parser.add_argument('--source', required=True, help='Non-sensitive source label for the export')
    import_parser.add_argument('--holdout-percent', type=positive_int, default=30, help='Approximate percentage of intents to hold out')
    import_parser.add_argument('--split-by-family', action='store_true',
                               help='Keep each supported family with two or more intents in both splits')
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
    command.add_argument('--count', type=positive_int, default=4, help='Scenarios to generate')
    family = command.add_mutually_exclusive_group()
    family.add_argument('--family', action='append', default=[], help='User problem family to sample (repeatable)')
    family.add_argument('--query-families', type=Path, help='Development family plan from visibility import-queries')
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
    _leaf(review_parser, 'review', review)

    qualify_parser = actions.add_parser('qualify', help='Check oracle and negative solution verdicts')
    qualify_parser.add_argument('--oracle', required=True, type=Path, help='Oracle task run artifact')
    qualify_parser.add_argument('--negative', required=True, type=Path, help='Negative solution task run artifact')
    _leaf(qualify_parser, 'qualify', qualify)

    report_parser = actions.add_parser('report', help='Join discovery and executable task outcomes')
    report_parser.add_argument('discovery', type=Path, help='Discovery artifact from visibility run')
    report_parser.add_argument('--usage', type=Path, action='append', required=True, help='Task run artifact (repeatable)')
    cli_flags.add(report_parser, 'output', '--out', dest='output', type=Path, required=True, help='Markdown report')
    _leaf(report_parser, 'report', report)
