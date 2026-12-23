# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Who answers each role of a novelty run, and what the run is expected to cost.

The command reads its flags; this module turns them into the (model, provider) of each role,
the three role clients, and the dollar estimate printed before a run. Command modules import
this module inside their functions, since importing it loads the novelty package.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable
import sys
from typing import TYPE_CHECKING

from dokimi.files import InputError
from dokimi.model_names import UNKNOWN_VENDOR, vendor_of

if TYPE_CHECKING:
    from dokimi.novelty.client import LLMClient


def judge_refs(args: argparse.Namespace) -> list[tuple[str, str]]:
    """The ``--judge PROVIDER/MODEL`` list as (model, provider) pairs; empty without the flag."""
    from dokimi.llm import ANSWER_PROVIDERS as PROVIDERS
    from dokimi.model_names import same_model

    refs = getattr(args, "judges", None) or []
    if refs and (getattr(args, "judge_model", None) or getattr(args, "judge_provider", None)):
        raise ValueError("--judge replaces --judge-model and --judge-provider; pass one form")
    out: list[tuple[str, str]] = []
    for ref in refs:
        provider, sep, model = ref.partition("/")
        if not sep or not model or provider not in PROVIDERS:
            raise ValueError(f"--judge {ref!r} is not PROVIDER/MODEL with PROVIDER one of "
                             f"{', '.join(PROVIDERS)}")
        if any(same_model(m, model) for m, _ in out):
            # one model would vote twice, and the panel keys each judge's verdicts by model name
            raise ValueError(f"--judge {ref!r}: model {model!r} is given twice")
        out.append((model, provider))
    return out


def add_panel_usd(args: argparse.Namespace, usd, by_role, n_tokens, tier, context_share, models):
    """The USD estimate with each panel judge after the first grading every answer again."""
    from dokimi.novelty.tiers import estimate_usd

    for model, provider in judge_refs(args)[1:]:
        if usd is None:
            break
        extra = estimate_usd({"judge": by_role.get("judge", 0)}, n_tokens,
                             {"judge": (model, provider)}, tier, context_share)
        if extra is None:
            models[f"judge {model}"] = (model, provider)
        usd = None if extra is None else round(usd + extra, 6)
    return usd


def extractor_provider(args: argparse.Namespace, fallback: str) -> str:
    """The provider of the extractor: ``--extract-provider``; else a bare ``--extract-model`` name's own vendor
    (when *fallback* is Anthropic or OpenAI); else *fallback*."""
    if args.extract_provider:
        return args.extract_provider
    vendor = vendor_of(args.extract_model) if args.extract_model else UNKNOWN_VENDOR
    if vendor in ("anthropic", "openai") and fallback in ("anthropic", "openai"):
        return vendor
    return fallback


def role_models(args: argparse.Namespace) -> dict[str, tuple[str, str]]:
    """The (model, provider) of each role, defaulting so roles never silently collapse."""
    from dokimi.novelty.client import default_judge

    panel = judge_refs(args)
    if panel:
        judge_model, judge_provider = panel[0]
    elif args.judge_model:
        judge_model, judge_provider = args.judge_model, args.judge_provider or args.provider
    else:
        # a CLI answerer with no judge provider judges on the same CLI, another family
        judge_model, judge_provider = default_judge(args.model, args.judge_provider, args.provider)
    extract_model = args.extract_model or judge_model
    extract_provider = extractor_provider(args, judge_provider)
    return {
        "extractor": (extract_model, extract_provider),
        "answerer": (args.model, args.provider),
        "judge": (judge_model, judge_provider),
    }


def estimate_usd(
    args: argparse.Namespace, n_tokens: int, by_role: dict[str, int], tier: str | None,
    context_share: float = 0.5,
) -> float | None:
    """The estimate's dollar figure; ``None`` when a role's model cannot be priced.

    The reason goes to stderr: a role whose model does not resolve, or a role with no list
    price, makes the figure unavailable, and the note names it. Each panel judge after the
    first is priced as grading every answer again.

    Raises:
        InputError: A ``--judge`` that is not a usable PROVIDER/MODEL, as the run itself refuses it.
    """
    from dokimi.llm_pricing import list_cost_usd
    from dokimi.novelty.tiers import estimate_usd as tier_estimate_usd

    try:
        judge_refs(args)
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    try:
        models = role_models(args)
    except ValueError as exc:
        print(f"The USD estimate is unavailable: {exc}", file=sys.stderr)
        return None
    usd = add_panel_usd(args, tier_estimate_usd(by_role, n_tokens, models, tier, context_share),
                        by_role, n_tokens, tier, context_share, models)
    if usd is None:
        unpriced = sorted(
            f"{role} ({model})"
            for role, (model, provider) in models.items()
            if list_cost_usd(model, provider, 1, 1) is None
        )
        print(
            "The USD estimate is unavailable: no list price in the litellm price map for "
            + ", ".join(unpriced),
            file=sys.stderr,
        )
    return usd


ROLES = ("extractor", "answerer", "judge")


def role_usd(args: argparse.Namespace, n_tokens: int, by_role: dict[str, int], tier: str | None,
             context_share: float = 0.5) -> dict[str, float] | None:
    """Each role's list-price dollars, panel judges after the first counted under ``judge``.

    ``None`` when a role has no price. Called once :func:`estimate_usd` has priced every role and
    panel judge, so the models resolve and the values sum to its ``expected_usd`` to rounding.
    """
    from dokimi.novelty.tiers import usd_by_role

    split = usd_by_role(by_role, n_tokens, role_models(args), tier, context_share)
    if split is None:
        return None
    for model, provider in judge_refs(args)[1:]:
        extra = usd_by_role({"judge": by_role.get("judge", 0)}, n_tokens,
                            {"judge": (model, provider)}, tier, context_share) or {}
        split["judge"] = split.get("judge", 0.0) + extra.get("judge", 0.0)
    return {role: round(split.get(role, 0.0), 6) for role in ROLES}


def least_sure_role(usd_by_role: dict[str, float]) -> dict[str, str]:
    """The role the dollar figure is least sure of, and why (#631, #1217).

    The role with the largest dollars at every tier; a tie goes to the first of extractor,
    answerer, judge. In 15 of the 17 paid runs of 2026-11-28, each priced at its own ``--dry-run``
    call counts with the refit profile, the role with the largest estimated dollars had the
    largest dollar error. The other two are triage runs where every role's error was under $0.01. At
    standard, study and untiered the role furthest off was the extractor, mostly through its call
    count.
    """
    role = max(ROLES, key=lambda name: usd_by_role[name])
    return {"role": role,
            "reason": f"the {role} has the most dollars, so an error in its call count or its "
                      "token profile moves the figure most"}


def add_role_usd(args: argparse.Namespace, estimate: dict, n_tokens: int, tier: str | None,
                 context_share: float) -> None:
    """Put ``usd_by_role`` and ``least_sure_role`` in a run estimate, both ``None`` without a figure."""
    split = None
    if estimate["expected_usd"] is not None:
        split = role_usd(args, n_tokens, estimate["estimate"]["by_role"], tier, context_share)
    estimate["usd_by_role"] = split
    estimate["least_sure_role"] = None if split is None else least_sure_role(split)


def least_sure_line(estimate: dict) -> str | None:
    """The stderr line naming the least sure role, its share of ``expected_usd`` and why."""
    least = estimate.get("least_sure_role")
    if not least:
        return None
    split = estimate["usd_by_role"]
    share = 100 * split[least["role"]] / (sum(split.values()) or 1)
    return f"Least sure of: {least['role']} ({share:.0f}% of expected_usd): {least['reason']}"


def add_panel_calls(args: argparse.Namespace, estimate: dict) -> None:
    """Count the panel's grading calls in a run estimate: each judge after the first grades every answer again."""

    try:
        extra_judges = max(0, len(judge_refs(args)) - 1)
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    extra = extra_judges * estimate["by_role"]["judge"]
    if not extra:
        return
    estimate["by_role"]["judge"] += extra
    for key in ("probe_calls", "total_calls", "total_calls_if_every_pair_escalates",
                "expected_calls"):
        estimate[key] += extra


def clients(args: argparse.Namespace):
    """Build the three role clients, defaulting so roles never silently collapse."""
    try:
        models = role_models(args)
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    return (
        client(*models["extractor"], "extractor", args),
        client(*models["answerer"], "answerer", args),
        client(*models["judge"], "judge", args),
    )


def usd_cap_refusal(max_usd: float | None, providers: Iterable[str]) -> str | None:
    """Why ``--max-usd`` cannot be enforced on these providers, before any call; ``None`` when it can.

    A CLI login (``claude-cli``, ``codex-cli``, ...) reports no charged price for a call, so a USD cap
    would stop the run after its first call. The refusal says so and names ``--max-calls``.
    """
    if max_usd is None:
        return None
    from dokimi.llm_cli import backend as cli_backend

    cli = sorted({p for p in providers if cli_backend(p) is not None})
    if not cli:
        return None
    return (f"--max-usd {max_usd:g} cannot be enforced on {', '.join(cli)}: a CLI login reports no charged "
            "price per call. Cap the run with --max-calls N instead, or use an API provider")


def measure_less(args: argparse.Namespace) -> str:
    """What a cap refusal suggests besides a higher ``--max-usd``: only the cost flags this leaf has."""
    flags = [text for name, text in (("tier", "a cheaper --tier"), ("max_atoms", "a lower --max-atoms"))
             if hasattr(args, name)]
    return f"measure less ({', '.join(flags)})" if flags else "measure less"


def cost_block(client: LLMClient, cap: float | None) -> dict:
    """The cli_output cost block of a command's model calls (``eval graph`` and ``eval coverage`` emit it)."""
    spend = client.spend()
    spent = round(spend.spent_usd, 6)
    return {"spent_usd": spent, "cap_usd": cap, "calls": spend.calls,
            "priced": not spend.unpriced_calls if spend.calls else None,
            "remaining_usd": round(cap - spent, 6) if cap is not None and not spend.unpriced_calls else None}


def spend_cap(args: argparse.Namespace, provider: str | None = None):
    """The invocation's one cap (``--max-usd``, ``--max-calls`` or both), shared by every role client.

    ``provider`` is the client's: a ``--max-usd`` that cannot be enforced on it (a CLI login reports
    no charged price) is refused here, before any call, with exit 2 and a pointer to ``--max-calls``.
    A cap a caller set itself (``args._spend_cap``, a catalog sweep) is used as it is, after the same check.
    """
    from dokimi.novelty.client import SpendCap

    limit = getattr(args, "max_usd", None)
    max_calls = getattr(args, "max_calls", None)
    refusal = usd_cap_refusal(limit, [provider] if provider else [])  # every role's provider, not only the first's
    if refusal:
        raise InputError(refusal)
    if getattr(args, "_spend_cap", None) is not None:
        return args._spend_cap
    if limit is None and max_calls is None:
        return None
    args._spend_cap = SpendCap(limit_usd=limit, max_calls=max_calls, measure_less=measure_less(args))
    return args._spend_cap


def client(model: str, provider: str, role: str, args: argparse.Namespace):
    """One role's client, sharing the invocation's ``--max-usd`` cap."""
    from dokimi.novelty.client import LLMClient

    return LLMClient(
        model=model, provider=provider, role=role,
        max_tokens=getattr(args, "max_tokens", None),
        cap=spend_cap(args, provider),
    )
