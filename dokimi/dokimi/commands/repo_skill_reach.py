# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""repo skill-reach: which Agent Skills a harness lists, from a fixture catalogue (skill_discovery.v1)."""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import sys
import tempfile
from pathlib import Path

from dokimi import cli_flags
from dokimi.exit_codes import EXIT_FAILURE
from dokimi.files import CredentialsError, InputError
from dokimi.repos.sign_in import add_flag as add_preflight_flag, apply_flag as apply_preflight_flag

DEFAULT_BUDGET = 0.10  # USD per scenario, for a harness whose invoke passes {budget}
SKILL_REACH_KIND = "repo skill-reach"  # the cli_output.v1 kind of this leaf


def cmd_repo_skill_reach(args: argparse.Namespace) -> None:
    """Skill-discovery probe: which skills one harness/version/model lists, from a fixture catalogue."""
    from dokimi import cli_output
    from dokimi.repos.skill_reach import format_table

    apply_preflight_flag(args)
    profile, budget, capped, selected, digest = _resolve(args)
    if args.dry_run:
        _emit_plan(args, profile, budget, selected)
        return
    spend = f"at most ${budget:g} each" if capped else "no spend cap (the timeout bounds each run)"
    print(f"{len(selected)} cases, {len(_scenario_ids(selected))} scenarios, {spend}", file=sys.stderr)
    preflight_costs: list[float | None] = []
    # --json: stdout holds only the one document, so the run's own lines go to stderr
    try:
        with cli_output.quiet_stdout() if args.json else contextlib.nullcontext():
            payload, path, reason = _run(args, profile, selected, digest, budget, Path(args.out), preflight_costs)
            if payload is not None and path is not None:
                print(format_table(payload))
                print(f"wrote {path}")
    except InputError as exc:
        if args.json and preflight_costs:
            _emit_preflight_error(args, exc, preflight_costs)
        raise
    _emit_result(args, payload, path, reason, preflight_costs)


def _scenario_ids(selected: list) -> list:
    from dokimi.repos.skill_reach import scenario_ids

    return scenario_ids(selected)


def _resolve(args: argparse.Namespace):
    """The profile, the cap and the selected cases, checked as typed: a usage error is an input error (exit 2)."""
    from dokimi.repos.harness_profile import ProfileError, load_profile
    from dokimi.repos.login_carry import LoginError, with_login
    from dokimi.repos.reach import ReachError
    from dokimi.repos.skill_reach import SkillReachError, read_catalogue

    try:
        if args.budget is not None and (not math.isfinite(args.budget) or args.budget <= 0):
            raise SkillReachError(f"--max-usd-per-cell must be > 0, got {args.budget:g}")
        profile = with_login(load_profile(args.harness)) if args.carry_login else load_profile(args.harness)
        # Only a profile whose invoke passes {budget} can cap the spend; the others are bounded by the timeout.
        capped = any("{budget}" in element for element in profile.invoke)
        if args.budget is not None and not capped:
            raise SkillReachError(f"--max-usd-per-cell: {profile.name} has no spend-cap flag, so the cap would "
                                  "not be enforced; drop --max-usd-per-cell (the timeout bounds each run)")
        budget = args.budget if args.budget is not None else DEFAULT_BUDGET
        cases, digest = read_catalogue(Path(args.catalogue) if args.catalogue else None)
        only = tuple(args.only or ())
        missing = sorted(set(only) - {c.id for c in cases})
        if missing:
            raise SkillReachError(f"--only {', '.join(missing)} matches no case")
        selected = [c for c in cases if not only or c.id in only]
        _refuse_what_a_run_would_refuse(args, profile, selected)
    except (ProfileError, LoginError, SkillReachError, ReachError) as exc:
        raise InputError(str(exc)) from exc
    return profile, budget, capped, selected, digest


def _emit_plan(args: argparse.Namespace, profile, budget: float, selected: list) -> None:
    from dokimi import cli_output

    argv = profile.argv(prompt="<ask>", model=args.model, tools="skills", max_turns=args.max_turns,
                        budget_usd=budget, bin_path=args.bin)
    plan = {"cases": [c.id for c in selected], "scenarios": [s for s, _ in _scenario_ids(selected)],
            "argv": argv, "declared": profile.skills}
    if args.json:  # the per-scenario cap is not a pre-call refusal here, so no cap in the estimate
        cli_output.emit_estimate(SKILL_REACH_KIND, plan, cap_usd=None)
    else:
        print(json.dumps(plan, indent=2))


def _run(args: argparse.Namespace, profile, selected: list, digest: str, budget: float,
         out_dir: Path, preflight_costs: list[float | None]) -> tuple[dict | None, Path | None, str | None]:
    """Return available scenario data, the saved path and any failure reason."""
    from dokimi.repos.harness_profile import ProfileError
    from dokimi.repos.reach import ReachError
    from dokimi.repos.sign_in import NotSignedIn
    from dokimi.repos.skill_reach import SkillReachError, run_skill_reach, save_skill_reach

    payload = None
    completed_scenarios: list[dict] = []
    try:  # a missing work dir or an unwritable --out-dir is a diagnostic, not a traceback
        payload = run_skill_reach(
            profile=profile, model=args.model, out_dir=out_dir, cases=selected,
            catalogue=Path(args.catalogue) if args.catalogue else None, catalogue_sha256=digest,
            bin_path=args.bin, work_dir=Path(args.work_dir) if args.work_dir else None, salt=args.salt,
            max_turns=args.max_turns, budget_usd=budget, timeout_s=args.timeout, keep=args.keep,
            on_preflight_cost=preflight_costs.append if args.json else None,
            on_scenario=completed_scenarios.append if args.json else None,
        )
        return payload, save_skill_reach(payload, out_dir), None
    except NotSignedIn as exc:  # the sign-in preflight: a missing credential, exit 2 (no_credentials), no scenario run
        raise CredentialsError(str(exc)) from exc
    except (ProfileError, SkillReachError, ReachError, OSError) as exc:
        print(f"✗ {exc}", file=sys.stderr)
        if payload is None and completed_scenarios:
            payload = {"partial": True, "scenarios": completed_scenarios}
        return payload, None, str(exc)


def _emit_result(args: argparse.Namespace, payload: dict | None, path: Path | None, reason: str | None,
                 preflight_costs: list[float | None]) -> None:
    from dokimi import artifacts, cli_output

    spend = sum(cost or 0.0 for cost in preflight_costs)
    calls = len(preflight_costs)
    priced = None not in preflight_costs
    if payload is not None:
        scenarios = payload["scenarios"]
        errored = sum(1 for s in scenarios if s["error"])
        if errored and reason is None:
            reason = f"{errored} scenario(s) errored"
        total = payload.get("summary", {}).get("cost_usd")
        spend += sum(row.get("cost_usd") or 0.0 for row in scenarios) if total is None else total
        calls += len(scenarios)
        priced = priced and all(row.get("cost_usd") is not None for row in scenarios)
    if args.json:
        partial = bool(payload and payload.get("partial"))
        data = artifacts.stamp("skill_discovery", payload) if payload is not None and not partial else payload
        status = "partial" if partial else "failed" if reason is not None else "complete"
        cli_output.emit_leaf(
            SKILL_REACH_KIND, data, status=status,
            reason=reason, cost=cli_output.cost_of(spent_usd=spend, calls=calls, priced=priced if calls else None),
            artifacts={"out": str(path)} if path is not None else None,
        )
    if reason is not None:
        sys.exit(EXIT_FAILURE)


def _emit_preflight_error(args: argparse.Namespace, exc: InputError, preflight_costs: list[float | None]) -> None:
    from dokimi import cli_output

    message = str(exc)
    next_steps = cli_output.input_help_steps(cli_output.input_help_argv(args))
    cost = cli_output.cost_of(spent_usd=sum(value or 0.0 for value in preflight_costs),
                              calls=len(preflight_costs), priced=None not in preflight_costs)
    cli_output.emit_leaf(SKILL_REACH_KIND, None, status="failed", reason=message,
                         error=cli_output.error_object(exc.error_code, message), cost=cost, next_steps=next_steps)


def _refuse_what_a_run_would_refuse(args: argparse.Namespace, profile, selected: list) -> None:
    """What a run refuses before it places anything, checked before a dry run too (so both refuse the same
    inputs); --out-dir is checked for a run only, since a dry run writes nothing."""
    from dokimi.repos.skill_reach import SkillReachError, check_profile, check_skill_ancestors, resolve_at, skill_dirs

    check_profile(profile)
    dirs = skill_dirs(profile)
    resolved = [resolve_at(case, dirs) for case in selected]  # every case: all() would stop at the first placeable
    if all(r is None for r in resolved):
        raise SkillReachError("no case could be placed: the profile declares no skill dir that a selected case names")
    if args.work_dir and not Path(args.work_dir).is_dir():
        raise SkillReachError(f"--work-dir {args.work_dir} is not a directory")
    # run_skill_reach checks a fixture under a temp dir made inside --work-dir: the same ancestors as this path
    parent = Path(args.work_dir or tempfile.gettempdir()).resolve()
    check_skill_ancestors(parent / "_", profile.guidance_names)
    if args.dry_run:  # a run refuses a work dir its config files cannot hold after its version command
        from dokimi.repos.runner import host_config_values

        profile.check_config_values(host_config_values(parent / "skill-reach-x" / "cfg-version"))
        return
    existing = Path(args.out) / "skill-traces"
    while not existing.exists() and existing != existing.parent:
        existing = existing.parent
    if not existing.is_dir():
        raise SkillReachError(f"--out-dir {args.out}: {existing} is not a directory")


def add_skill_reach_parser(repo_sub, positive_int) -> None:
    skill_p = repo_sub.add_parser(
        "skill-reach",
        help="Skill-discovery probe: place token-seeded SKILL.md fixtures (project, user and client dirs, "
        "nesting, symlinks, name collisions, description formats) in a fresh workspace and HOME and report "
        "which skills a harness lists (skill_discovery.v1). Costs one cheap-model call per scenario.",
    )
    skill_p.add_argument("--harness", default="claude-code",
                         help="Built-in profile name or a harness_profile.v1 YAML path (default: claude-code); "
                         "it needs a `skills` block and a `skills` tool mode")
    skill_p.add_argument("--model", required=True, help="Model string passed to the harness as it is")
    skill_p.add_argument("--catalogue", default=None,
                         help="A skill_fixtures.v1 YAML (default: the built-in repos/skill_fixtures.yaml)")
    skill_p.add_argument("--only", action="append", default=None, metavar="CASE",
                         help="Place only this case id; repeatable")
    skill_p.add_argument("--bin", default=None, help="Harness executable (default: the profile's `bin`)")
    cli_flags.add(skill_p, "output", "--out-dir", dest="out", default="skill-reach-out",
                         help="Output directory: skill-discovery.json and skill-traces/")
    skill_p.add_argument("--work-dir", default=None, dest="work_dir",
                         help="Parent of the temporary fixture (default: the system temp dir). No ancestor may "
                         "hold guidance or a skills dir.")
    skill_p.add_argument("--salt", default=None, help="Token salt (default: random per run)")
    skill_p.add_argument("--max-turns", type=positive_int, default=4, dest="max_turns",
                         help="Agent turns allowed per scenario (default: 4)")
    cli_flags.add(skill_p, "spend", "--max-usd-per-cell", type=float, default=None, dest="budget", metavar="X",
                  help="Per-scenario USD cap (default: 0.10). Refused for a harness with no spend-cap flag "
                       "(codex, copilot): the timeout is their only bound")
    skill_p.add_argument("--timeout", type=positive_int, default=300, help="Per-scenario seconds")
    skill_p.add_argument("--keep", action="store_true", help="Keep the temporary fixture")
    skill_p.add_argument("--carry-login", action="store_true", dest="carry_login", help=cli_flags.CARRY_LOGIN_HELP)
    skill_p.add_argument("--dry-run", action="store_true", dest="dry_run",
                         help="Print the cases, scenarios and argv; run nothing")
    cli_flags.add(skill_p, "output", "--json", action="store_true",
                  help="Print cli_output.v1 on stdout (the plan under data for --dry-run, else the payload)")
    add_preflight_flag(skill_p)
    skill_p.set_defaults(func=cmd_repo_skill_reach, emits_cli_output=True, cli_kind=SKILL_REACH_KIND)
