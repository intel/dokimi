# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``--rewrite`` calls of ``eval triggers generate``: priced under ``--dry-run``, capped by ``--max-usd``.

Part of #94 (F1b, spend: paid-guards slice 4). The command's flags and writes stay in
:mod:`dokimi.commands.catalog`; this module owns what a rewrite costs and when it may run.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from functools import cache

from dokimi import spend_preview
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE
from dokimi.files import InputError
from dokimi.spend import SpendCap, SpendCapReached

# A rewrite's reply is one short first-person question: 200 tokens is the assumption the estimate prices.
REWRITE_REPLY_TOKENS = 200


# The provider resolver of ``eval triggers generate`` (catalog's ``_trigger_rewrite_model``), passed in: this module
# is imported by the command module, so it cannot import that module back.
Resolver = Callable[..., tuple[str, str]]


def build_queries(args: argparse.Namespace, sources, catalog, specs, resolve: Resolver):
    """The trigger set with its --rewrite calls priced and capped. A dry run exits 0 before any call is made.

    A stop at the --max-usd cap, and one at a permanent provider error (an invalid key, an unknown model), exit 1
    here: the set is written after the last rewrite, so no file is left.
    """
    from dokimi.external import trigger_set as ts

    check_rewrite_flags(args)
    if args.rewrite and (args.dry_run or args.max_usd is not None):
        refused = rewrite_gate(args, sources, catalog, specs, resolve)
        if refused is not None:
            return refused
    cap = SpendCap(args.max_usd) if args.max_usd is not None else None
    rewrite = trigger_rewriter(args, ts.REWRITE_PROMPT, resolve, cap)
    try:
        return ts.build_trigger_set(sources, catalog, rewrite=rewrite, specs=specs)
    except SpendCapReached as exc:
        from dokimi.novelty.routing_stop import PERMANENT_REASON

        what = f"{exc}; no trigger set was written" if exc.reason == PERMANENT_REASON else f"the --max-usd cap was reached: {exc}"
        print(f"Error: {what}", file=sys.stderr)
        sys.exit(EXIT_FAILURE)


def check_rewrite_flags(args: argparse.Namespace) -> None:
    """Refuse a bad combination of --rewrite flags before any call; a dry run without --rewrite exits 0 here."""
    if args.max_usd is not None and not args.rewrite:
        raise InputError("--max-usd needs --rewrite: a trigger set makes no model call without it")
    if args.dry_run and not args.rewrite:
        print("Dry run: no --rewrite, so the trigger set makes no model call; nothing is written.")
        sys.exit(0)
    if args.rewrite and not args.model:
        raise InputError("--rewrite needs --model")


def trigger_rewriter(args: argparse.Namespace, prompt: str, resolve: Resolver,
                     cap: SpendCap | None = None) -> Callable[[str], str] | None:
    if not args.rewrite:
        return None
    from dokimi.llm import llm_call, llm_call_with_usage
    from dokimi.novelty.routing_stop import stop_if_run_wide

    @cache
    def rewrite_model() -> tuple[str, str]:
        return resolve(args.model, args.provider, named=args.rewrite_provider_named)

    def rewrite(text: str) -> str:
        model, provider = rewrite_model()
        try:
            if cap is None:
                return llm_call(prompt + text, model=model, provider=provider)
            # Under --max-usd: the cap is checked before the call and the call's usage is counted after it.
            cap.before_call(model)
            reply, usage = llm_call_with_usage(prompt + text, model=model, provider=provider)
            cap.record(usage, model)
            return reply
        except Exception:  # a permanent provider error stops the run; any other error propagates as it did
            stop_if_run_wide()
            raise

    return rewrite


def price_rewrites(args: argparse.Namespace, queries, resolve: Resolver) -> str | None:
    """Price the --rewrite calls before any is made: one per question. Returns the gate verdict (None: go ahead)."""
    from dokimi.external import trigger_set as ts

    model, provider = resolve(args.model, args.provider, named=args.rewrite_provider_named)
    prompts = [ts.REWRITE_PROMPT + q.text for q in queries]
    return spend_preview.gate(lambda: prompts, model=model, provider=provider, reply_tokens=REWRITE_REPLY_TOKENS,
                              dry_run=args.dry_run, max_usd=args.max_usd,
                              mid_run_stop_note=f"a stop mid-run exits {EXIT_FAILURE} and writes no set")


def rewrite_gate(args: argparse.Namespace, sources, catalog, specs, resolve: Resolver):
    """Under --dry-run or --max-usd: exit 0 after a dry run, exit 3 when the estimate is refused; otherwise return.

    A set with an unknown expected skill is returned unrewritten: the caller refuses it, so no rewrite is paid for.
    """
    from dokimi.external import trigger_set as ts

    # Client-free: labels and lint only, the rewrite step is left out.
    queries = ts.build_trigger_set(sources, catalog, rewrite=None, specs=specs)
    if ts.lint_summary(queries)["unknown_expected"]:
        return queries
    verdict = price_rewrites(args, queries, resolve)
    if verdict == spend_preview.REFUSED:
        sys.exit(EXIT_INCONCLUSIVE)
    if verdict == spend_preview.DRY:
        sys.exit(0)
    return None
