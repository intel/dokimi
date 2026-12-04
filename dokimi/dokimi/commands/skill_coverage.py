# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval skill-coverage``: which checks of an eval set exercise each requirement of a SKILL.md (#220, A5).

Makes two model calls through the novelty client: one lists the skill's requirements, one names the
eval set's checks that would detect a violation of each. It prints a Markdown table; ``--out`` writes a
``skill_coverage.v1`` artifact. The result is a list of candidate checks, not a score: the command exits 0
whenever the map was made, and no flag turns it into a gate. Exits 2 on an unreadable input or an ``--out``
that would overwrite one, 3 when ``--max-usd`` refuses the run before its first call, 1 when the model gives
no usable reply or the cap is reached mid-run. ``--dry-run`` prints a list-price estimate of the two calls
and exits 0 without calling a model.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dokimi import cli_flags
from dokimi.cli_types import positive_usd
from dokimi.commands.novelty_run import add_call_cap
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE
from dokimi.files import InputError

def _model_ref(value: str) -> tuple[str, str]:
    from dokimi.eval.judge import JUDGE_PROVIDERS

    provider, _, model = value.partition("/")
    if provider not in JUDGE_PROVIDERS or not model.strip():
        raise argparse.ArgumentTypeError(
            f"expected PROVIDER/MODEL with PROVIDER one of {', '.join(JUDGE_PROVIDERS)}, got {value!r}")
    return provider, model.strip()


def _client(args: argparse.Namespace):
    from dokimi.novelty.client import LLMClient, SpendCap

    provider, model = args.model
    max_calls = getattr(args, "max_calls", None)
    cap = SpendCap(limit_usd=args.max_usd, max_calls=max_calls) if args.max_usd is not None or max_calls else None
    # The client's default output ceiling: a reasoning model spends part of it on hidden reasoning, so a smaller
    # one can return no text. This command always uses that default.
    return LLMClient(model=model, provider=provider, role="coverage", cap=cap, output_limit_configurable=False)


def _refuse_out_over_input(out: str, inputs: list[Path]) -> None:
    """Exit 2 when ``--out`` cannot be resolved or would overwrite an input (or the ``.rejected`` sibling)."""
    try:
        target = Path(out)
        outputs = (target, target.with_name(target.name + ".rejected"))  # save_artifact removes that sibling
        resolved = {p.resolve() for p in inputs}
        clobbers = any(p.resolve() in resolved for p in outputs)
    except (OSError, RuntimeError, ValueError) as exc:  # a symlink loop: Python 3.11/3.12 raise RuntimeError
        raise InputError(f"cannot resolve {out}: {exc}") from exc
    if clobbers:
        raise InputError(f"--out would overwrite an input file: {out}")
    # Refused here, before the paid calls: save_artifact would fail on these after both have run. A symlink is
    # written through, so the write lands in the folder of its target; a rejected payload lands beside the link.
    path = Path(out)
    landing = Path(os.path.realpath(path))
    if os.path.lexists(landing) and not landing.is_file():
        what = "a directory" if landing.is_dir() else "not a plain file"
        raise InputError(f"cannot write {out}: it is {what}")
    for folder in dict.fromkeys((path.parent, landing.parent)):  # the link's folder and its target's folder
        if not folder.is_dir():
            raise InputError(f"cannot write {out}: its folder {folder} does not exist")
        if not os.access(folder, os.W_OK):
            raise InputError(f"cannot write {out}: its folder {folder} is not writable")


def _guard_inputs(skill: Path, evals: Path) -> list[Path]:
    """Every file the command reads: the SKILL.md (inside a skill directory), the eval inputs and the check files."""
    from dokimi.eval_coverage import input_files
    from dokimi.skill_coverage import check_files

    target = skill / "SKILL.md" if skill.is_dir() else skill
    return [target, *input_files(evals), *check_files(evals)]


def _check_out_target(args: argparse.Namespace, evals: Path) -> None:
    """Refuse an ``--out`` that would overwrite an input or cannot be resolved; a no-op without ``--out``."""
    if not args.out:
        return
    try:
        inputs = _guard_inputs(Path(args.skill), evals)
    except (OSError, RuntimeError, ValueError) as exc:
        raise InputError(f"cannot resolve the eval inputs under {evals}: {exc}") from exc
    _refuse_out_over_input(args.out, inputs)


def _estimate_line(est: dict) -> str:
    usd = est["usd"]
    price = f"~${usd:.6f} at list prices" if usd is not None else "no list price for this model"
    n = est["calls"]
    calls = {1: "one model call", 2: "two model calls"}.get(n, f"{n} model calls")
    return f"Estimate: {calls}, ~{est['prompt_tokens']} prompt + {est['reply_tokens']} reply tokens, {price}"


def _print_estimate(est: dict, max_usd: float | None, refusal: str | None) -> None:
    """Print the estimated list-price cost and what ``--max-usd`` does to a real run."""
    print(_estimate_line(est))
    if refusal:
        print(f"Real run: refused before the first call (exit 3): {refusal}")
    elif max_usd is not None:
        print(f"Real run: within --max-usd {max_usd:g}; the cap is still checked before each call "
              "(a stop mid-run exits 1)")
    print("The estimate is not the bill. Dry run: no model was called and nothing was written.")


def _cap_refusal(max_usd: float | None, est: dict, provider: str = "") -> str | None:
    """Why a real run is refused before its first call under ``--max-usd``, or None when it may proceed."""
    from dokimi.novelty.cost import usd_cap_refusal

    if (cli := usd_cap_refusal(max_usd, [provider])) is not None:  # no price per call: the cap would stop at call 1
        return cli
    if max_usd is None or (est["usd"] is not None and est["usd"] <= max_usd):
        return None
    if est["usd"] is None:
        return f"--max-usd {max_usd:g} cannot be enforced: the model has no list price"
    return f"--max-usd {max_usd:g} stops it before the first call: the estimated cost (${est['usd']}) exceeds the cap"


def _calls_refusal(max_calls: int | None, est: dict) -> str | None:
    """Why ``--max-calls`` stops a real run before it can finish: the cap is below the calls the command makes."""
    if max_calls is None or max_calls >= est["calls"]:
        return None
    return (f"--max-calls {max_calls} is below the {est['calls']} model calls this command makes, so it would "
            "stop part-way with nothing saved")


def _price_first(args: argparse.Namespace, skill, checks) -> bool:
    """Price the two calls before any client is built. True when the command stops here: a dry run (exit 0), or a
    real run whose estimate is over ``--max-usd``, or whose ``--max-calls`` is below the calls it makes (exit 3, no call made)."""
    max_calls = getattr(args, "max_calls", None)
    if not args.dry_run and args.max_usd is None and max_calls is None:
        return False

    from dokimi import skill_coverage as sc

    provider, model = args.model
    est = sc.estimate_coverage(skill, checks, provider, model)
    refusal = _cap_refusal(args.max_usd, est, provider) or _calls_refusal(max_calls, est)
    if args.dry_run:
        _print_estimate(est, args.max_usd, refusal)
        return True
    if refusal:
        print(_estimate_line(est), file=sys.stderr)
        print(f"Error: {refusal}; no call was made", file=sys.stderr)
        sys.exit(EXIT_INCONCLUSIVE)
    return False


def cmd_eval_skill_coverage(args: argparse.Namespace) -> None:
    from dokimi.artifacts import save_artifact
    from dokimi.novelty.client import SpendCapReached
    from dokimi.skill_coverage import (
        SkillCoverageError, check_budget, coverage_report, extract_requirements, load_checks, map_requirements,
        read_skill, render_markdown,
    )

    evals = Path(args.evals)
    try:
        if not evals.exists():
            raise ValueError(f"{evals} does not exist")
        skill = read_skill(Path(args.skill))
        checks = load_checks(evals)
        if not checks:
            raise ValueError(f"no evals.json rows or task tests under {evals}")
        check_budget(checks)  # refuse before the first paid call
    except (OSError, ValueError) as exc:
        raise InputError(str(exc)) from exc
    _check_out_target(args, evals)

    if _price_first(args, skill, checks):
        return
    client = _client(args)
    try:
        requirements, requirements_dropped, requirements_unusable = extract_requirements(skill, client)
        links = map_requirements(requirements, checks, client)
    except SpendCapReached as exc:
        flag = "--max-calls" if exc.reason == "call_cap" else "--max-usd"
        print(f"Error: the {flag} cap was reached: {exc}", file=sys.stderr)
        sys.exit(EXIT_FAILURE)
    except SkillCoverageError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(EXIT_FAILURE)
    provider, model = args.model
    report = coverage_report(skill, requirements, checks, links, evals_root=str(evals), model=model,
                             provider=provider, cost=client.cost_summary(),
                             requirements_dropped=requirements_dropped,
                             requirements_unusable=requirements_unusable)
    print(render_markdown(report))  # printed first: a failed write after both paid calls must not lose the table
    if args.out:
        try:
            save_artifact("skill_coverage", report, Path(args.out))
        except (OSError, ValueError) as exc:
            raise InputError(f"cannot write {args.out}: {exc}") from exc


def register_eval(eval_sub) -> None:
    from dokimi.defaults import DEFAULT_JUDGE_MODEL, DEFAULT_JUDGE_PROVIDER

    p = eval_sub.add_parser(
        "skill-coverage",
        help="Which checks of an eval set exercise each SKILL.md requirement; uncovered ones are candidate checks")
    p.add_argument("skill", help="SKILL.md, or a skill directory holding one")
    p.add_argument("evals", help="evals.json, a skill directory (evals/evals.json) or a tasks root, as for eval coverage")
    p.add_argument("--model", type=_model_ref, default=(DEFAULT_JUDGE_PROVIDER, DEFAULT_JUDGE_MODEL),
                   metavar="PROVIDER/MODEL",
                   help=f"Model that lists and maps the requirements (default {DEFAULT_JUDGE_PROVIDER}/{DEFAULT_JUDGE_MODEL})")
    p.add_argument("--max-usd", type=positive_usd, default=None, dest="max_usd", metavar="X",
                   help="Refuse before the first call when the estimated list-price cost is over this, or the model has no list price, or the provider is a CLI login, which reports no price: use --max-calls (USD, exit 3); a real run also stops at the cap mid-run (exit 1)")
    add_call_cap(p)
    cli_flags.add(p, "dry_run", "--dry-run", action="store_true", dest="dry_run",
                  help="Price the two model calls at list prices and print the estimate; call no model, "
                       "build no client, write nothing. Inputs and --out are still checked")
    p.add_argument("--out", metavar="FILE", default=None, help="skill_coverage.v1 JSON to write")
    p.set_defaults(func=cmd_eval_skill_coverage)
