# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Price a command's model calls at list prices before any is made: ``--dry-run`` and the ``--max-usd`` refusal.

The prompts are built without a client, so the estimate and the refusal cost no model call and build no client.
"""

from __future__ import annotations

import sys
from decimal import Decimal
from typing import Any, Callable, Sequence

from dokimi.llm_cli import backend

#: What ``gate`` returned when the command stops here: a dry run, or a refused real run.
DRY = "dry"
REFUSED = "refused"

# Reply tokens assumed per call for the --dry-run estimate and the --max-usd check before the first call.
# Here, not in dokimi.questions: importing that package pulls in optional deps (httpx) that commands must not need.
CLASSIFY_REPLY_TOKENS = 400  # a short JSON object
REVIEW_REPLY_TOKENS = 800  # one score per dimension, a reason and flags


def price_calls(prompts: Sequence[str], model: str, provider: str, reply_tokens: int) -> dict[str, Any]:
    """Token counts and list-price cost of one call per prompt, priced before any call is made.

    Each prompt is counted at four characters a token, and each reply is assumed to be ``reply_tokens``.
    ``usd`` is ``None`` when any call has no list price: a cap cannot be enforced on it.
    """
    from dokimi.llm_pricing import list_cost_usd

    prompt_tokens = [len(p) // 4 + 1 for p in prompts]
    prices = [list_cost_usd(model, provider, tokens, reply_tokens) for tokens in prompt_tokens]
    priced = [p for p in prices if p is not None]
    usd = float(sum(Decimal(str(p)) for p in priced)) if len(priced) == len(prices) else None
    return {"calls": len(prompts), "prompt_tokens": sum(prompt_tokens),
            "reply_tokens": reply_tokens * len(prompts), "usd": usd}


def estimate_line(est: dict[str, Any]) -> str:
    """The one-line estimate: calls, prompt and reply tokens, and the list-price cost (or that there is none)."""
    usd = est["usd"]
    price = f"~${usd:.6f} at list prices" if usd is not None else "no list price for this model"
    n = est["calls"]
    calls = {1: "one model call", 2: "two model calls"}.get(n, f"{n} model calls")
    return f"Estimate: {calls}, ~{est['prompt_tokens']} prompt + {est['reply_tokens']} reply tokens, {price}"


def cap_refusal(max_usd: float | None, est: dict[str, Any], *, provider: str = "") -> str | None:
    """Why the run is refused before its first call under ``--max-usd``, or None when it may proceed."""
    if max_usd is None:
        return None
    if backend(provider) is not None:
        return (f"--max-usd {max_usd:g} cannot be enforced on {provider}: "
                "a CLI login reports no charged price per call. Use an API provider")
    if est["usd"] is not None and est["usd"] <= max_usd:
        return None
    if est["usd"] is None:
        return f"--max-usd {max_usd:g} cannot be enforced: the model has no list price"
    return f"--max-usd {max_usd:g} stops it before the first call: the estimated cost (${est['usd']}) exceeds the cap"


def gate(build_prompts: Callable[[], Sequence[str]], *, model: str, provider: str, reply_tokens: int,
         dry_run: bool, max_usd: float | None, mid_run_stop_note: str = "a stop mid-run exits 1",
         into: dict[str, Any] | None = None) -> str | None:
    """None when the run may make its calls; DRY after a dry run's estimate (exit 0); REFUSED when a real run's
    estimate is over ``max_usd``, the model has no list price or the run uses a CLI login.
    A plain run is not priced at all. ``mid_run_stop_note`` describes the caller's exit on a cap stop.
    ``into`` receives the ``estimate`` and the ``refusal`` (or None) when the run is priced, for a --json document."""
    if not dry_run and max_usd is None:
        return None
    est = price_calls(build_prompts(), model, provider, reply_tokens)
    refusal = cap_refusal(max_usd, est, provider=provider)
    if into is not None:
        into.update(estimate=est, refusal=refusal)
    if dry_run:
        print(estimate_line(est))
        if max_usd is not None:
            print(f"Real run: refused before the first call (exit 3): {refusal}" if refusal else
                  f"Real run: within --max-usd {max_usd:g}; the cap is still checked before each call "
                  f"({mid_run_stop_note})")
        print("The estimate is not the bill. Dry run: no model was called and nothing was written.")
        return DRY
    if refusal:
        print(estimate_line(est), file=sys.stderr)
        print(f"Error: {refusal}; no call was made", file=sys.stderr)
        return REFUSED
    return None
