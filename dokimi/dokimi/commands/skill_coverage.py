# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval skill-coverage``: which checks of an eval set exercise each requirement of a SKILL.md (#220, A5).

Makes two model calls through the novelty client: one lists the skill's requirements, one names the
eval set's checks that would detect a violation of each. It prints a Markdown table; ``--out`` writes a
``skill_coverage.v1`` artifact. The result is a list of candidate checks, not a score: the command exits 0
whenever the map was made, and no flag turns it into a gate. Exits 2 on an unreadable input or an ``--out``
that would overwrite one, 3 when ``--max-usd`` or ``--max-calls`` refuses the run before its first call, 1 when
the model gives no usable reply, a provider error is permanent or outlasts the retries, or a cap is reached
mid-run. ``--dry-run`` prints a list-price estimate of the two calls and exits 0 without calling a model.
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
from dokimi.spend_preview import cap_refusal, estimate_line as _estimate_line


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
    return cap_refusal(max_usd, est)


def _calls_refusal(max_calls: int | None, est: dict) -> str | None:
    """Why ``--max-calls`` stops a real run before it can finish: the cap is below the calls the command makes."""
    if max_calls is None or max_calls >= est["calls"]:
        return None
    return (f"--max-calls {max_calls} is below the {est['calls']} model calls this command makes, so it would "
            "stop part-way with nothing saved")


def _price_first(args: argparse.Namespace, skill, checks) -> tuple[dict | None, str | None, str | None]:
    """Return the estimate, any refusal, and its limit code before a model client is built."""
    max_calls = getattr(args, "max_calls", None)
    if not args.dry_run and args.max_usd is None and max_calls is None:
        return None, None, None

    from dokimi import skill_coverage as sc

    provider, model = args.model
    est = sc.estimate_coverage(skill, checks, provider, model)
    refusal = _cap_refusal(args.max_usd, est, provider)
    limit = "max_usd" if refusal else None
    if refusal is None:
        refusal = _calls_refusal(max_calls, est)
        limit = "max_calls" if refusal else None
    if args.dry_run:
        _print_estimate(est, args.max_usd, refusal)
    elif refusal:
        print(_estimate_line(est), file=sys.stderr)
        print(f"Error: {refusal}; no call was made", file=sys.stderr)
    return est, refusal, limit


def _save_report(report: dict, out: str) -> dict:
    """Save the map and return any failure to add to the command outcome."""
    from dokimi.artifacts import ArtifactValidationError, save_artifact

    try:
        save_artifact("skill_coverage", report, Path(out))
    except ArtifactValidationError as exc:
        return {"report": None, "stop": f"skill_coverage artifact rejected: {exc}"}
    except (OSError, ValueError) as exc:
        return {"report": None, "stop": f"cannot write {out}: {exc}", "write_error": True}
    return {}


def _failed_stop(exc: Exception) -> str:
    """The message of a failed coverage run: the skill's own error, or a provider error that is permanent or
    outlasted the retries (nothing was written). Any other exception is re-raised."""
    from dokimi.llm import is_retryable
    from dokimi.novelty.routing_stop import is_run_wide, permanent_stop
    from dokimi.skill_coverage import SkillCoverageError

    if isinstance(exc, SkillCoverageError):
        return str(exc)
    if is_retryable(exc):  # it reaches here only once dokimi.llm has no attempt left
        return f"a transient error ran out of retries: {str(exc)[:200] or type(exc).__name__}; nothing was written"
    if not is_run_wide(exc):
        raise exc
    return f"{permanent_stop(exc)}; nothing was written"


def _coverage(args: argparse.Namespace) -> dict:
    """The run: prices first, then the two calls, then the table and ``--out``. Returns what happened; the human
    lines are printed here. ``stop`` is the message of a run that failed (exit 1), ``cap_stop`` says it was the cap."""
    from dokimi.novelty.client import SpendCapReached
    from dokimi.eval_coverage import unread_evals_notes
    from dokimi.skill_coverage import (
        check_budget, coverage_report, extract_requirements, load_checks, map_requirements,
        read_skill, render_markdown,
    )
    from dokimi import cli_output

    evals = Path(args.evals)
    try:
        if not evals.exists():
            raise ValueError(f"{evals} does not exist")
        skill = read_skill(Path(args.skill))
        checks = load_checks(evals)
        unread = unread_evals_notes(evals)
        if not checks:
            raise ValueError("; ".join([f"no evals.json rows or task tests under {evals}", *unread]))
        for note in unread:
            print(f"Warning: {note}", file=sys.stderr)
        check_budget(checks)  # refuse before the first paid call
    except (OSError, ValueError) as exc:
        raise InputError(str(exc)) from exc
    _check_out_target(args, evals)

    est, refusal, limit = _price_first(args, skill, checks)
    if args.dry_run or refusal:
        return {"dry_run": args.dry_run, "est": est, "refusal": refusal, "report": None, "cost": None,
                "stop": None, "limit": limit}
    client = _client(args)

    def cost() -> dict:
        spend = client.spend()
        return cli_output.cost_of(spent_usd=spend.spent_usd, calls=spend.calls, cap_usd=args.max_usd,
                                  priced=not spend.unpriced_calls if spend.calls else None)

    try:
        requirements, requirements_dropped, requirements_unusable = extract_requirements(skill, client)
        links = map_requirements(requirements, checks, client)
    except SpendCapReached as exc:
        limit = "max_calls" if exc.reason == "call_cap" else "max_usd"
        flag = "--" + limit.replace("_", "-")
        return {"dry_run": False, "est": None, "refusal": None, "report": None, "cost": cost(),
                "stop": f"the {flag} cap was reached: {exc}", "limit": limit}
    except Exception as exc:  # noqa: BLE001 - a failed run is exit 1; _failed_stop re-raises any other error
        return {"dry_run": False, "est": None, "refusal": None, "report": None, "cost": cost(),
                "stop": _failed_stop(exc), "limit": None}
    provider, model = args.model
    report = coverage_report(skill, requirements, checks, links, evals_root=str(evals), model=model,
                             provider=provider, cost=client.cost_summary(),
                             requirements_dropped=requirements_dropped,
                             requirements_unusable=requirements_unusable)
    print(render_markdown(report))  # printed first: a failed write after both paid calls must not lose the table
    outcome = {"dry_run": False, "est": None, "refusal": None, "report": report, "cost": cost(),
               "stop": None, "limit": None}
    if args.out:
        outcome.update(_save_report(report, args.out))
    return outcome


def _emit_coverage(args: argparse.Namespace, outcome: dict) -> None:
    """The cli_output.v1 document of a --json run: the estimate, the map (data) or the stop."""
    from dokimi import cli_output

    kind = "eval skill-coverage"
    if outcome.get("write_error"):  # a usage error after the calls: the document still reports what they cost
        cli_output.emit(cli_output.error_document(kind, "input", outcome["stop"],
                                                  run_id=cli_output.current_run_id(), reason=outcome["stop"],
                                                  cost=outcome["cost"]))
        return
    est = outcome["est"]
    if outcome["dry_run"] or outcome["refusal"]:
        data = {"dry_run": outcome["dry_run"], "estimate": est, "refusal": outcome["refusal"]}
        refusal = None if outcome["dry_run"] else outcome["refusal"]  # a dry run exits 0 whatever the cap says
        cli_output.emit_estimate(kind, data, cap_usd=args.max_usd, refusal=refusal,
                                 limit_code=outcome["limit"] or "max_usd")
        return
    if outcome["report"] is not None:
        cli_output.emit_leaf(kind, outcome["report"], cost=outcome["cost"],
                             artifacts={"out": args.out} if args.out else None)
        return
    limit = outcome["limit"]
    status = "budget_stopped" if limit else "failed"
    limits = [{"code": limit, "text": outcome["stop"]}] if limit else []
    cli_output.emit(cli_output.envelope(kind, run_id=cli_output.current_run_id(), status=status,
                                        reason=outcome["stop"], cost=outcome["cost"], limits=limits))


def cmd_eval_skill_coverage(args: argparse.Namespace) -> None:
    if not args.json:
        outcome = _coverage(args)
    else:
        from dokimi import cli_output

        with cli_output.quiet_stdout():  # the table and the progress lines go to stderr: stdout is the document
            outcome = _coverage(args)
        _emit_coverage(args, outcome)
    if outcome.get("write_error"):  # the paid calls ran: the document (--json) already holds their cost
        raise InputError(outcome["stop"])
    if outcome["refusal"] and not outcome["dry_run"]:
        sys.exit(EXIT_INCONCLUSIVE)
    if outcome["stop"]:
        print(f"Error: {outcome['stop']}", file=sys.stderr)
        sys.exit(EXIT_FAILURE)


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
    p.add_argument("--json", action="store_true",
                   help="Print cli_output.v1 on stdout (the skill_coverage.v1 map under data; the estimate under "
                        "a dry run or a refusal)")
    p.set_defaults(func=cmd_eval_skill_coverage, emits_cli_output=True, cli_kind="eval skill-coverage")
