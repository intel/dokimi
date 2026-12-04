# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``catalog trigger-probe``: run a trigger set through real Claude Code, one fresh run per query."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from dokimi import cli_flags
from dokimi.atomic_write import write_text_atomic
from dokimi.utils import InputError, read_json_input
from dokimi.write_probe import can_write


#: Status of a run whose known-positive guard failed: no labelled query ran.
_INVALID = "invalid: skill not visible"
_NOT_LOADED = "invalid: skill not loaded"  # the harness listed the skill, the explicit request did not load it
_ERROR = "error: known-positive run failed"  # the guard run ended in an error, not a missing skill
_NOT_LISTED = "invalid: skill not listed"
_SUSPECT = "suspect: turn limit"
# Above this share of runs ending at --max-turns with no skill loaded, recall is not a measurement.
SUSPECT_NO_LOAD_SHARE = 0.10


def cmd_catalog_trigger_probe(args: argparse.Namespace) -> None:
    from dokimi.eval.arm_summary import summarize_skill_selection
    from dokimi.harnesses import trigger_probe as tp
    from dokimi.skills import discover_skills

    catalog = Path(args.catalog)
    if not catalog.is_dir():
        raise InputError(f"--catalog is not a directory: {catalog}")
    try:
        skills = discover_skills(catalog)
        names = {s.name for s in skills}
        # Claude Code lists a top-level project skill under its directory's name, not its frontmatter name.
        # A nested skill is not offered at all, and a directory named like another skill is no alias for this one.
        top = {s.name: Path(s.path).parent.name for s in skills
               if Path(s.path).parent.parent.resolve() == catalog.resolve()}
        folder_of = {n: folder for n, folder in top.items() if folder not in names}
    except (OSError, ValueError) as exc:
        raise InputError(f"--catalog: {exc}") from exc
    if args.target and args.target not in names:
        raise InputError(f"--target {args.target!r} is not a skill in --catalog "
                         f"(have: {', '.join(sorted(names))})")
    # Checked before any paid run, so a bad --out costs nothing.
    out_path = Path(args.out)
    partial = out_path.with_name(out_path.name + ".partial")
    if out_path.is_dir() or not out_path.parent.is_dir() or not can_write(out_path.parent, child=partial.name):
        raise InputError(f"--out: not a writable file path: {out_path}")
    if not args.timeout > 0:
        raise InputError(f"--timeout must be > 0, got {args.timeout}")
    # Absolute: each run's cwd is a scratch dir, where a relative path names nothing.
    claude = shutil.which(args.claude)
    if claude is None:
        raise SystemExit(f"{args.claude!r} is not on PATH")
    queries = _labelled_queries(args, names)
    cfg = tp.ProbeConfig(model=args.model, max_turns=args.max_turns, timeout_sec=args.timeout,
                         stock=not args.sealed, listing_budget_fraction=args.listing_budget_fraction,
                         claude=os.path.abspath(claude))
    known = _known_positive_guard(args, names, catalog, cfg, out_path, folder_of)

    done: list = []
    lock = threading.Lock()

    def one(q):
        rec = tp.probe_trigger_set([q], catalog, cfg, trials=args.trials)[0]
        with lock:  # what has run so far survives a later failure or a kill
            done.append(rec)
            _write(partial, {"partial": True, "answers": done})
        print(f"{q.id}: " + ", ".join(
            f"{a}={'+'.join(v['tool_usage']['skill']['first_turn_loaded']) or '-'}"
            + (f" ({v['error']})" if v["error"] else "") for a, v in rec["arms"].items()),
            file=sys.stderr)
        return rec

    with ThreadPoolExecutor(max(1, args.concurrency)) as pool:
        records = list(pool.map(one, queries))
    runs = [v for r in records for v in r["arms"].values()]
    not_listed, listed_as_folder, no_load, suspect = _listing_and_turns(runs, names, folder_of, args.max_turns)
    _rename_loads(runs, {folder: n for n, folder in listed_as_folder.items()})
    cost = sum(v["metrics"]["cost_usd"] or 0 for r in records for v in r["arms"].values())
    cost += (known or {}).get("cost_usd") or 0
    version = next((v["tool_usage"]["skill"]["claude_code_version"] for r in records
                    for v in r["arms"].values() if v["tool_usage"]["skill"]["claude_code_version"]), None)
    status = _NOT_LISTED if not_listed else (_SUSPECT if suspect else ("ok" if known else "unchecked"))
    out = {
        **_header(args, catalog, known, status, cost, version),
        "max_turns_hit": sum(v["metrics"].get("result_subtype") == "error_max_turns" for v in runs),
        "max_turns_no_load": no_load,
        "not_listed": not_listed,
        **({"listed_as_folder": listed_as_folder} if listed_as_folder else {}),
        "answers": records,
        "skill_selection_summary": summarize_skill_selection(records),
    }
    _write(out_path, out)
    partial.unlink(missing_ok=True)
    print(json.dumps({"status": out["status"], "cost_usd": out["cost_usd"],
                      "claude_code_version": out["claude_code_version"],
                      "max_turns_hit": out["max_turns_hit"], "max_turns_no_load": out["max_turns_no_load"],
                      "not_listed": not_listed,
                      "summary": {a: {k: s[k] for k in ("recall", "false_trigger_rate", "misroute_rate", "n_failed")}
                                  for a, s in out["skill_selection_summary"].items()}}, indent=2))
    print(f"wrote {args.out}")
    if not_listed:
        raise SystemExit(f"catalog skills Claude Code did not list: {', '.join(not_listed)}")


def _listing_and_turns(runs: list, names: set[str], folder_of: dict[str, str], max_turns: int):
    """Catalog skills Claude Code did not list, those it listed by their directory's name, the runs that hit
    --max-turns before any skill load, and whether that share makes recall suspect."""
    listed = {s.rpartition(":")[2] for v in runs for s in v["tool_usage"]["skill"]["listed"]}
    if runs and not listed:  # an older Claude Code, or every run failed before its init event
        print("warning: Claude Code listed no skills in any run; not_listed was not checked",
              file=sys.stderr)
    # A skill the harness never offered (a nested layout) reads as a 0% recall; say so instead of scoring it.
    # One listed under its directory's name (not its frontmatter name) is offered and loads: warn, do not refuse.
    not_listed = sorted(n for n in names - listed if folder_of.get(n) not in listed) if listed else []
    listed_as_folder = {n: folder_of[n] for n in sorted(names - listed) if folder_of.get(n) in listed}
    for n, folder in listed_as_folder.items():
        print(f"warning: {n} is listed by Claude Code as {folder!r}, its directory's name; it loads, but users "
              f"see {folder!r} and a second skill in a directory of that name would collide", file=sys.stderr)
    no_load = sum(v["metrics"].get("result_subtype") == "error_max_turns" and not v["tool_usage"]["skill"]["first_turn_loaded"]
                  for v in runs)
    suspect = bool(runs) and no_load / len(runs) > SUSPECT_NO_LOAD_SHARE
    if suspect:
        print(f"warning: {no_load} of {len(runs)} runs hit --max-turns {max_turns} before any skill load; "
              "they score as no load, so recall is understated: raise --max-turns", file=sys.stderr)
    return not_listed, listed_as_folder, no_load, suspect


def _rename_loads(runs: list, alias: dict[str, str]) -> None:
    """Score a load of a skill under its directory's name (``Skill(skill)``) as a load of the skill it names."""
    for v in runs:
        skill = v["tool_usage"]["skill"]
        for key in ("first_turn_loaded", "loaded"):
            skill[key] = [alias.get(n, n) for n in skill[key]]
        skill["selected"] = alias.get(skill["selected"], skill["selected"])


def _header(args: argparse.Namespace, catalog: Path, known, status: str, cost: float, version) -> dict:
    """The fields every output carries, whether the run was probed or refused by the guard."""
    return {
        "harness": "claude-code",
        "status": status,
        "known_positive": known,
        "mode": "sealed" if args.sealed else "stock",
        "model": args.model,
        "catalog": str(catalog),
        "trials": args.trials,
        "max_turns": args.max_turns,
        "listing_budget_fraction": args.listing_budget_fraction,
        "claude_code_version": version,
        "cost_usd": round(cost, 4),
    }


def _known_positive_guard(args: argparse.Namespace, names: set, catalog: Path, cfg, out_path: Path,
                          folder_of: dict[str, str]):
    """The known-positive record, or None when skipped. A failed guard writes the invalid output and exits 1.

    A skill the harness never loads on an explicit request would score every query 0%, which reads as a
    finding; this refuses the run before any labelled query, which costs one query.
    """
    if args.no_known_positive:
        return None
    from dokimi.harnesses import trigger_probe as tp

    if not names:  # the guard's default target is the first catalog skill: with none, nothing to probe
        raise InputError(f"--catalog holds no skills: {catalog}")
    skill = args.target or sorted(names)[0]
    known = tp.known_positive(skill, catalog, cfg, folder=folder_of.get(skill))
    if known["passed"]:
        return known
    # A run that errored says so: "not visible" would read as the harness hiding the skill.
    if known["error"]:
        status = _ERROR
    else:
        status = _NOT_LOADED if {skill, folder_of.get(skill)} & set(known["listed"]) else _INVALID
    _write(out_path, {**_header(args, catalog, known, status, known.get("cost_usd") or 0,
                                known.get("claude_code_version")),
                      "max_turns_hit": 0, "max_turns_no_load": 0, "not_listed": [], "answers": [], "skill_selection_summary": {}})
    out_path.with_name(out_path.name + ".partial").unlink(missing_ok=True)
    print(json.dumps({"status": status, "known_positive": known}, indent=2))
    raise SystemExit(f"{status}: {known['query']!r} did not load {known['skill']!r}"
                     + (f" ({known['error']})" if known["error"] else "") + "; no labelled query was run")


def _labelled_queries(args: argparse.Namespace, names: set) -> list:
    """The labelled queries to run; a label naming no *names* skill is an input error."""
    from dokimi.external import trigger_set as ts

    data = read_json_input(args.trigger_set, flag="--trigger-set")  # InputError names the file
    try:
        _fmt, queries = ts.read_trigger_set(data, target=args.target)
    except (OSError, ValueError) as exc:
        raise InputError(f"--trigger-set: {exc}") from exc
    queries = [q for q in queries if q.labelled][: args.limit or None]
    if not queries:  # else nothing runs, and an empty summary reads as a probe that ran
        raise InputError(f"--trigger-set has no labelled queries: {args.trigger_set}"
                         + (f" (read with --target {args.target!r})" if args.target else ""))
    # As the skill-catalog: arm refuses it: a label no run can load scores as a miss.
    unknown = sorted({s for q in queries for s in q.acceptable} - names)
    if unknown:
        raise InputError(f"--trigger-set: expected_skill names no skill in --catalog: "
                         f"{', '.join(unknown)}")
    return queries


def _write(path: Path, data: dict) -> None:
    write_text_atomic(path, json.dumps(data, indent=2) + "\n")


def register(catalog_sub, positive_int) -> None:
    """Add ``catalog trigger-probe`` to the ``catalog`` group."""
    p = catalog_sub.add_parser(
        "trigger-probe",
        help="Run each trigger-set query in a fresh, unannounced Claude Code session with the "
             "catalog installed as project skills; score which skill it invokes",
    )
    p.add_argument("--catalog", required=True, help="Directory of skills, installed as .claude/skills")
    p.add_argument("--trigger-set", required=True, dest="trigger_set",
                   help="skill-reach QuerySet, skill-creator set (with --target) or questions with expected_skill")
    p.add_argument("--target", help="Target skill of a skill-creator set")
    p.add_argument("--model", help="--model passed to claude (default: the harness default)")
    cli_flags.add(p, "reps", "--reps", type=positive_int, default=1, dest="trials", metavar="N",
                  help="Fresh runs per query (default: 1)")
    p.add_argument("--max-turns", type=positive_int, default=8, dest="max_turns",
                   help="claude --max-turns (default: 8); every run that hit it is counted in max_turns_hit, "
                        "those without a Skill call (scored as no load) also in max_turns_no_load; above 10%% "
                        "of runs the status is 'suspect: turn limit'")
    p.add_argument("--timeout", type=float, default=300.0, help="Seconds per run (default: 300)")
    p.add_argument("--concurrency", type=positive_int, default=4, help="Queries run at once (default: 4)")
    p.add_argument("--limit", type=positive_int, help="Only the first N labelled queries")
    p.add_argument("--listing-budget-fraction", type=float, dest="listing_budget_fraction",
                   help="skillListingBudgetFraction for the run (default: the harness's own, 0.01)")
    p.add_argument("--sealed", action="store_true",
                   help="Switch off bundled skills as the docker-claude arms do (default: stock harness)")
    p.add_argument("--claude", default="claude", help="claude executable (default: claude)")
    p.add_argument("--no-known-positive", action="store_true", dest="no_known_positive",
                   help="Skip the known-positive guard: one explicit run that must load a catalog skill "
                        "before the labelled queries; a failed guard exits 1 with an 'invalid: ...' "
                        "or 'error: ...' status")
    p.add_argument("--out", required=True, help="Output JSON path")
    p.set_defaults(func=cmd_catalog_trigger_probe)
