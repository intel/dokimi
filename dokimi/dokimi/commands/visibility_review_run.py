# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Preflight, reservations, and resume for visibility review commands."""

from __future__ import annotations

import argparse
import json
import logging
import math
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Any

from dokimi import cli_flags, cli_output, llm_cli
from dokimi.artifacts import stamp, validate_artifact
from dokimi.cli_types import positive_int, positive_usd
from dokimi.commands.tasks_checkpoint import locked_run
from dokimi.commands.visibility_score import guard_output, load_data, write_private
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE
from dokimi.files import InputError
from dokimi.llm import LLM, resolve_model
from dokimi.llm_pricing import list_cost_usd
from dokimi.metrics.usage import UsageRecord
from dokimi.process_io import json_utf8_bytes
from dokimi.spend import Spend, SpendCap, SpendCapReached
from dokimi.spend_preview import REVIEW_REPLY_TOKENS
from dokimi.visibility_score import fingerprint

_VERSION = 'visibility_review_checkpoint.v1'
_SELECTION = 'hash-ranked/v1'
_MAX_TOKENS = REVIEW_REPLY_TOKENS
logger = logging.getLogger(__name__)
Trial = tuple[str, str, Callable[[str], dict[str, Any]]]
Verdicts = dict[str, tuple[dict[str, Any], dict[str, Any] | None]]
ReviewInputs = tuple[dict[str, Any], dict[str, Any]]


@dataclass(frozen=True)
class Route:
    provider: str
    model: str

    def price(self, tokens: int) -> float | None:
        if llm_cli.backend(self.provider) is not None:
            return None
        value = list_cost_usd(self.model, self.provider, tokens, _MAX_TOKENS)
        return value if value is not None and math.isfinite(value) and value >= 0 else None

    def identity(self) -> list[str]:
        return [self.provider, self.model, resolve_model(self.model, self.provider)]


@dataclass(frozen=True)
class Attempt:
    trial: Trial
    slot: int
    key: str
    tokens: int
    size: int
    price: float | None


@dataclass(frozen=True)
class ReviewPlan:
    trials: list[Trial]
    routes: list[Route]
    selected: set[str]
    seed: int
    identity: str
    intent_ids: dict[str, str]
    attempts: list[Attempt]

    def estimate(self, completed: set[str]) -> dict[str, Any]:
        pending = [attempt for attempt in self.attempts if attempt.key not in completed]
        prices = [attempt.price for attempt in pending if attempt.price is not None]
        return {
            'scenarios': len(self.trials), 'selected': len(self.selected), 'planned_calls': len(self.attempts),
            'remaining_calls': len(pending),
            'max_request_bytes': max((attempt.size for attempt in self.attempts), default=0),
            'prompt_tokens_estimate': sum(attempt.tokens for attempt in pending),
            'output_token_limit': _MAX_TOKENS, 'maximum_output_tokens': len(pending) * _MAX_TOKENS,
            'estimated_usd': sum(prices) if len(prices) == len(pending) else None,
            'route_pricing': [
                {'role': 'primary' if slot == 0 else 'secondary',
                 'priced': all(attempt.price is not None for attempt in self.attempts if attempt.slot == slot)}
                for slot, _ in enumerate(self.routes)
            ],
            'selection_policy': _SELECTION, 'seed': self.seed,
        }


@dataclass(frozen=True)
class ReviewResult:
    verdicts: Verdicts
    spend: Spend
    metadata: dict[str, Any]
    stop: str | None


def _plan(args: argparse.Namespace, trials: list[Trial], inputs: ReviewInputs) -> ReviewPlan:
    routes = [Route(args.provider, args.model)]
    if args.second_model is not None:
        routes.append(Route(args.second_provider, args.second_model))
    if len(routes) == 2 and routes[0].identity()[-1] == routes[1].identity()[-1]:
        raise InputError('Use different model routes for --model and --judge')
    fraction = args.judge_fraction if args.judge_fraction is not None else Decimal(1)
    if len(routes) == 1 and (args.judge_fraction is not None or args.judge_seed is not None):
        raise InputError('Second-judge sampling requires --judge')
    keys = [key for key, _, _ in trials]
    if len(set(keys)) != len(keys):
        raise InputError('Visibility review IDs must be unique')
    seed = args.judge_seed if args.judge_seed is not None else 0
    ranked = sorted(keys, key=lambda key: (fingerprint([seed, key]), key))
    sample_size = math.ceil(Fraction(fraction) * len(keys))
    selected = set(ranked[:sample_size]) if len(routes) == 2 else set()
    identity = fingerprint({
        'version': _VERSION, 'inputs': inputs, 'prompts': sorted((key, prompt) for key, prompt, _ in trials),
        'routes': [route.identity() for route in routes], 'output_tokens': _MAX_TOKENS,
        'selection': [_SELECTION, float(fraction), seed, sorted(selected)],
    })
    attempts = []
    price_attempts = args.dry_run or args.max_usd is not None or args.checkpoint is not None
    for trial in trials:
        key, prompt, _ = trial
        size = len(prompt.encode('utf-8', errors='strict'))
        # Reserve at one token per UTF-8 byte plus message framing on a currency-capped run.
        tokens = size + 128
        for slot in range(2 if key in selected else 1):
            price = routes[slot].price(tokens) if price_attempts else None
            attempts.append(Attempt(trial, slot, fingerprint([identity, key, slot]), tokens, size, price))
    intent_ids = {fingerprint([identity, intent['id']]): intent['id'] for intent in inputs[1]['intents']}
    return ReviewPlan(trials, routes, selected, seed, identity, intent_ids, attempts)


def _restore_attempt(row: dict[str, Any], attempt: Attempt, plan: ReviewPlan) -> dict[str, Any] | None:
    costs = (row['cost_usd'], row.get('reserved_usd'))
    if any(cost is not None and not math.isfinite(cost) for cost in costs):
        raise ValueError('Non-finite cost')
    if row['status'] != 'complete':
        return None
    verdict = row['verdict']
    intent_key = verdict['intent_id']
    if intent_key is not None:
        verdict = {**verdict, 'intent_id': plan.intent_ids[intent_key]}
    return attempt.trial[2](json.dumps(verdict))


def _load_records(plan: ReviewPlan, target: Path | None, resume: bool
                  ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    if target is None:
        return [], {}
    if not resume:
        if target.exists() or target.is_symlink():
            raise InputError('Review checkpoint already exists. Use --resume or a new --checkpoint directory.')
        return [], {}
    journal = load_data('visibility_review_checkpoint', target, '--checkpoint')
    if journal['run_sha256'] != plan.identity:
        raise InputError('Review checkpoint inputs, routes, rubric or sampling changed. Use a new --checkpoint directory.')
    attempts = {attempt.key: attempt for attempt in plan.attempts}
    completed: dict[str, dict[str, Any]] = {}
    records = journal['attempts']
    for row in records:
        key = row['key']
        if key not in attempts or key in completed:
            raise InputError('Review checkpoint has an invalid attempt sequence')
        try:
            verdict = _restore_attempt(row, attempts[key], plan)
        except (KeyError, TypeError, ValueError, OverflowError, RecursionError) as exc:
            raise InputError('Review checkpoint contains an invalid attempt') from exc
        if verdict is not None:
            completed[key] = verdict
    return records, completed


def _persist(target: Path | None, plan: ReviewPlan, records: list[dict[str, Any]]) -> None:
    if target is not None:
        journal = {'schema_version': _VERSION, 'run_sha256': plan.identity, 'attempts': records}
        write_private(target, json.dumps(journal, ensure_ascii=True, allow_nan=False, indent=2) + '\n',
                      option='--checkpoint')


def _attempt(client: LLM, trial: Trial) -> tuple[dict[str, Any], UsageRecord | None]:
    try:
        response = client.chat([{'role': 'user', 'content': trial[1]}])
    except Exception as exc:  # noqa: BLE001 - keep provider details out of the checkpoint and output
        logger.warning('Visibility judge request failed: %s', type(exc).__name__)
        usage = getattr(exc, 'usage', None)
        return {'error': 'provider_failure'}, usage if isinstance(usage, UsageRecord) else None
    try:
        text = response.text if isinstance(response.text, str) else ''
        return trial[2](text), response.usage
    except (TypeError, ValueError, RecursionError):
        return {'error': 'malformed_verdict'}, response.usage


def _restore_spend(budget: SpendCap, plan: ReviewPlan, records: list[dict[str, Any]]) -> None:
    prices = {attempt.key: attempt.price for attempt in plan.attempts}
    for row in records:
        if row['status'] != 'complete' and row['cost_usd'] is None:
            budget.restore_interrupted(row.get('reserved_usd', prices[row['key']]))
        else:
            budget.add_call(UsageRecord(cost_usd=row['cost_usd']))
    budget.started_calls = budget.calls


def _run(budget: SpendCap, plan: ReviewPlan, target: Path | None,
         records: list[dict[str, Any]], completed: dict[str, dict[str, Any]]) -> ReviewResult:
    _restore_spend(budget, plan, records)
    clients: dict[int, LLM] = {}
    outcomes = {
        row['key']: {'error': row['status'] if row['status'] != 'reserved' else 'interrupted'}
        for row in records if row['status'] != 'complete'
    }
    outcomes.update(completed)
    stop = None
    for attempt in plan.attempts:
        if attempt.key in completed:
            continue
        route = plan.routes[attempt.slot]
        try:
            budget.before_call(route.model, reserve_usd=attempt.price or 0)
        except SpendCapReached as exc:
            stop = exc.reason
            break
        if attempt.slot not in clients:
            clients[attempt.slot] = LLM(route.model, provider=route.provider, max_retries=0,
                                        max_tokens=_MAX_TOKENS, disable_transport_retries=True)
        row: dict[str, Any] = {'key': attempt.key, 'status': 'reserved', 'reserved_usd': attempt.price,
                               'cost_usd': None, 'verdict': None}
        records.append(row)
        _persist(target, plan, records)
        verdict, usage = _attempt(clients[attempt.slot], attempt.trial)
        outcomes[attempt.key] = verdict
        settled = Spend()
        settled.add_call(usage)
        cost = None if settled.unpriced_calls else settled.spent_usd
        accepted = 'error' not in verdict
        row.update(status='complete' if accepted else verdict['error'], cost_usd=cost)
        if accepted:
            intent_id = verdict['intent_id']
            row['verdict'] = {
                **verdict,
                'intent_id': None if intent_id is None else fingerprint([plan.identity, intent_id]),
            }
        try:
            budget.record(usage, route.model, reserve_usd=attempt.price or 0)
        except SpendCapReached as exc:
            stop = exc.reason
            break
        finally:
            _persist(target, plan, records)

    if stop is not None and not records:
        _persist(target, plan, records)

    by_slot = {(attempt.trial[0], attempt.slot): outcomes.get(attempt.key, {'error': 'not_run'})
               for attempt in plan.attempts}
    verdicts = {key: (by_slot[key, 0], by_slot.get((key, 1))) for key, _, _ in plan.trials}
    pairs = [(primary, other) for primary, other in verdicts.values() if other is not None]
    confirmed = [(primary, other) for primary, other in pairs if 'error' not in primary and 'error' not in other]
    return ReviewResult(verdicts, budget, {
        'total': len(plan.trials), 'selected': len(plan.selected), 'completed': len(confirmed),
        'disputed': sum({k: v for k, v in p.items() if k != 'reason'} !=
                        {k: v for k, v in q.items() if k != 'reason'} for p, q in confirmed),
        'failed': sum(any('error' in row and row['error'] != 'not_run' for row in (p, q)) for p, q in pairs),
        'pending': sum(any(row.get('error') == 'not_run' for row in (p, q)) for p, q in pairs),
        'seed': plan.seed, 'selection_policy': _SELECTION,
        'calls': budget.calls, 'unknown_cost_calls': budget.unpriced_calls, 'known_usd': budget.known_usd,
    }, stop)


@contextmanager
def run_review(args: argparse.Namespace, trials: list[Trial], inputs: ReviewInputs, paths: list[Path],
               budget: SpendCap) -> Iterator[ReviewResult | None]:
    """Run the review and hold the checkpoint lock while the caller publishes its files."""
    if args.resume and args.checkpoint is None:
        raise InputError('--resume requires --checkpoint')
    target = args.checkpoint / 'review-checkpoint.json' if args.checkpoint is not None else None
    if target is not None:
        guard_output(target, paths, option='--checkpoint')
        guard_output(args.checkpoint / '.task-run.lock', paths, option='--checkpoint')
    plan = _plan(args, trials, inputs)
    if args.max_usd is not None and any(attempt.price is None for attempt in plan.attempts) and not args.dry_run:
        message = '--max-usd requires a priced route for every selected judge.'
        if args.json:
            cli_output.emit_estimate(args.cli_kind, plan.estimate(set()), cap_usd=args.max_usd, refusal=message)
        else:
            print(message)
        raise SystemExit(EXIT_INCONCLUSIVE)
    if args.dry_run:
        _, completed = _load_records(plan, target, args.resume)
        estimate = plan.estimate(set(completed))
        if args.json:
            cli_output.emit_estimate(args.cli_kind, estimate, cap_usd=args.max_usd)
        else:
            print(json.dumps(estimate, indent=2))
        yield None
        return
    lock = locked_run(args.checkpoint, description='visibility review checkpoint') if target is not None else nullcontext()
    with lock:
        records, completed = _load_records(plan, target, args.resume)
        yield _run(budget, plan, target, records, completed)


def bounded(args: argparse.Namespace) -> bool:
    return bool(args.dry_run or args.resume or any(value is not None for value in (
        args.max_calls, args.max_usd, args.checkpoint, args.judge_fraction, args.judge_seed)))


def finish_budget_stop(args: argparse.Namespace, result: ReviewResult, payload: dict[str, Any]) -> None:
    if result.stop is None:
        return
    reason = 'Visibility review reached its call cap.' if result.stop == 'call_cap' else (
        'Visibility review cannot price a reserved attempt.' if result.stop == 'no_price'
        else 'Visibility review reached its currency cap.')
    if args.json:
        cli_output.emit(cli_output.stop_document(
            args.cli_kind, payload, SystemExit(EXIT_INCONCLUSIVE),
            limit_code=cli_output.limit_code_of({'partial': {'reason': result.stop}}), reason=reason,
            cost=cli_output.cost_from_spend(result.spend, cap_usd=args.max_usd)))
    else:
        print(reason)
    raise SystemExit(EXIT_INCONCLUSIVE)


def review_questions(args: argparse.Namespace) -> None:
    from dokimi.visibility_question_review import question_review_inputs, question_review_report

    inputs = [args.questions, args.intents]
    if args.decisions_out is not None:
        guard_output(args.decisions_out, [*inputs, args.output], option='--export-decisions')
        inputs.append(args.decisions_out)
    guard_output(args.output, inputs)
    bundle = load_data('visibility_questions', args.questions, 'questions')
    reference = load_data('visibility_intents', args.intents, '--intents')
    spend = SpendCap(args.max_usd, max_calls=args.max_calls)
    try:
        bindings, trials = question_review_inputs(bundle, reference)
        with run_review(args, trials, (bundle, reference), [*inputs, args.output], spend) as result:
            if result is None:
                return
            output = question_review_report(
                bundle, reference, bindings, result.verdicts, f'{args.provider}/{args.model}',
                f'{args.second_provider}/{args.second_model}' if args.second_model is not None else None, spend.calls)
            output['review_run'] = result.metadata
            payload = stamp('visibility_question_review', output)
            validate_artifact('visibility_question_review', payload)
            text = json_utf8_bytes(json.dumps(payload, ensure_ascii=False, indent=2) + '\n').decode('utf-8')
            write_private(args.output, text)
            if args.decisions_out is not None:
                write_private(args.decisions_out, ''.join(json.dumps(row) + '\n' for row in output['decisions']),
                              option='--export-decisions')
    except (OSError, ValueError, RecursionError, OverflowError) as exc:
        message = str(exc) if isinstance(exc, InputError) else 'Could not validate, review or save visibility questions'
        error = InputError(message)
        if args.json and spend.calls:
            cost = cli_output.cost_from_spend(spend, cap_usd=args.max_usd)
            cli_output.emit(cli_output.write_failure_document(
                args.cli_kind, error, cost, help_argv=cli_output.input_help_argv(args)))
        raise error from exc
    summary = output['summary']
    public = {**summary, 'review_run': result.metadata}
    finish_budget_stop(args, result, public)
    if args.json:
        cli_output.emit_leaf(args.cli_kind, public,
                             status='partial' if summary['status'] == 'incomplete' else 'complete',
                             cost=cli_output.cost_from_spend(spend, cap_usd=args.max_usd))
    else:
        print(f"Question review {summary['status']}. Reviewed {summary['reviewed']} questions.")
        if summary['ineligible_matches']:
            print(f"Ineligible matches excluded from coverage: {summary['ineligible_matches']}.")
    if summary['errors']:
        raise SystemExit(EXIT_FAILURE)
    if summary['disputed']:
        raise SystemExit(EXIT_INCONCLUSIVE)


def _judge_fraction(value: str) -> Decimal:
    message = 'must be greater than zero and at most one'
    try:
        fraction = Decimal(value)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError(message) from exc
    if not fraction.is_finite() or not 0 < float(fraction) or fraction > 1:
        raise argparse.ArgumentTypeError(message)
    return fraction


def add_options(parser: argparse.ArgumentParser) -> None:
    parser.epilog = (f'Bounded review requests allow up to {_MAX_TOKENS} output tokens and '
                     'disable automatic retries in Dokimi and its API transport.')
    cli_flags.add(parser, 'dry_run', '--dry-run', action='store_true', help='Estimate review without model calls')
    cli_flags.add(parser, 'spend', '--max-calls', type=positive_int, help='Cumulative cap on review attempts')
    cli_flags.add(parser, 'spend', '--max-usd', type=positive_usd, help='Cumulative USD budget for priced routes')
    parser.add_argument('--checkpoint', type=Path, help='Private directory for atomic review checkpoints')
    parser.add_argument('--resume', action='store_true', help='Reuse valid verdicts from --checkpoint')
    parser.add_argument('--judge-fraction', type=_judge_fraction, help='Fraction of questions to send to the second judge')
    parser.add_argument('--judge-seed', type=int, help='Seed for deterministic second-judge sampling')
