# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval draft-evals``: draft evals for the uncovered core and rare_critical nodes of a need graph (#331).

Paid. It reads the graph and the coverage map that ``eval coverage`` wrote and maps nothing itself: an eval with no
usable map entry is an input error, named, before any model call. It writes only its own draft file (never the
user's evals, never the map). A rerun drafts every target again; nothing resumes.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dokimi import cli_flags
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE
from dokimi.files import InputError

_FLAG = "--draft-evals"
_LIMIT_CODES = {"call_cap": "max_calls", "spend_cap": "max_usd"}


def check_draft_output(target: str, inputs: set[Path], map_path: Path, rows=(),
                       controlled: list[Path] | tuple = ()) -> None:
    """Refuse, before any model call, a --draft-evals that cannot be written: a symlink (a loop too), a directory,
    another file that is not a regular one (a FIFO, a socket), a missing parent, a place this user cannot write, an
    input file (the evals, the graph, the map, a controls report) or its ``.rejected`` sibling, or a path inside or
    linked to a controlled task. Raises ``InputError``; nothing is written."""
    from dokimi.agent_run.controls import refuse_control_output

    path = Path(target)
    if path.is_symlink():  # a symlink loop is one too; is_symlink does not follow it
        raise InputError(f"{_FLAG} is a symlink, name a regular file: {target}")
    if path.is_dir():
        raise InputError(f"{_FLAG} is a directory: {target}")
    if path.exists() and not path.is_file():  # a FIFO or a socket: the save would block on it or fail after the calls
        raise InputError(f"{_FLAG} is not a regular file: {target}")
    if not path.parent.is_dir():
        raise InputError(f"{_FLAG}: the directory {path.parent} does not exist")
    if not os.access(path.parent, os.W_OK | os.X_OK) or (path.exists() and not os.access(path, os.W_OK)):
        raise InputError(f"{_FLAG}: cannot write {target}")
    from dokimi.commands.eval_coverage import _refuse_over

    verifier_dirs = {directory for row in rows for directory in row.verifier_dirs}
    rejected_map = map_path.with_name(map_path.name + ".rejected").resolve()  # the map's sidecar: a map save unlinks it
    _refuse_over(target, _FLAG, inputs | {map_path.resolve(), rejected_map}, verifier_dirs)
    from dokimi.commands._output import check_artifact_output

    check_artifact_output(target, label=_FLAG, keep_parents=False)  # the save's own probe, before any paid call
    if controlled:  # a control task is never written over, by a path inside it or a link to one of its files
        refuse_control_output(path, list(controlled), _FLAG)


def _stop_message(stopped: str, drafts: dict) -> str:
    from dokimi.commands.eval_coverage import _STOP_REASONS
    from dokimi.novelty.routing_stop import PERMANENT_REASON

    if stopped == PERMANENT_REASON:
        return (f"a permanent error stopped the drafting ({drafts['stop_error'] or 'provider error'}) with "
                f"{drafts['not_attempted']} target(s) not attempted; fix the provider error and rerun: a rerun drafts "
                "every target again and replaces the drafts file")
    if stopped == "no_price":  # raising the cap cannot price a model: the fix is the price, or no cap
        return (f"a call with no known price stopped the drafting with {drafts['not_attempted']} target(s) not "
                "attempted; price the model or drop --max-usd to run unmetered, then rerun: a rerun drafts every "
                "target again and replaces the drafts file")
    return (f"the drafting stopped at the {_STOP_REASONS.get(stopped, stopped)} with {drafts['not_attempted']} "
            "target(s) not attempted; raise the cap and rerun: a rerun drafts every target again and replaces the "
            "drafts file")


def _status(stopped: str | None, failed: int) -> str:
    from dokimi.novelty.routing_stop import PERMANENT_REASON

    if stopped == PERMANENT_REASON:
        return "partial"
    if stopped:
        return "budget_stopped"
    return "partial" if failed else "complete"


def _exit(stopped: str | None, failed: int) -> None:
    from dokimi.novelty.routing_stop import PERMANENT_REASON

    if stopped == PERMANENT_REASON:
        sys.exit(EXIT_FAILURE)
    if stopped:
        sys.exit(EXIT_INCONCLUSIVE)
    if failed:
        sys.exit(EXIT_FAILURE)


def _rate(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def _draft_report(graph, rows, root: Path, map_path: Path, name: str, controls_selected: set) -> dict:
    """The coverage report the targets are read from: the map's entries for the evals this run checks, no model call."""
    from dokimi.eval_coverage import coverage_report, graph_digest
    from dokimi.eval_coverage_map import PROMPT_VERSION, fresh_entries, mappings

    chosen = [r for r in rows if (r.source, r.id) in controls_selected]
    entries = fresh_entries(graph, chosen, map_path, model=name)
    map_info = {"file": map_path.name, "entries": len(entries), "graph_digest": graph_digest(graph)}
    return coverage_report(graph, mappings(entries), str(root), map_info=map_info,
                           mapper={"model": name, "prompt_version": PROMPT_VERSION, "unmapped": 0, "stopped": None})


def cmd_eval_draft_evals(args: argparse.Namespace) -> None:
    """Write the drafts. Exit 3 when a budget stop ended the drafting (the drafts made so far are kept), 1 when a
    permanent provider error stopped it or a draft call failed on an item, 2 on an input this run cannot use (an
    unmapped eval, a draft output that cannot be written). The floors and verdict are ``eval coverage``'s.
    """
    from dokimi.cli_output import emit_leaf
    from dokimi.commands.eval_coverage import _controlled, _inputs, _write
    from dokimi.eval_coverage import expectation_key, input_files
    from dokimi.eval_drafts import DEFAULT_KEY, KIND, draft_targets, run_drafts
    from dokimi.llm import PROVIDER_ALIASES
    from dokimi.novelty.client import LLMClient
    from dokimi.novelty.cost import cost_block, spend_cap

    root, graph, graph_path, rows, map_path = _inputs(args)
    inputs = {graph_path.resolve(), *input_files(root, rows)}
    selected = {(r.source, r.id) for r in rows}
    if args.controls_report:  # before any paid call: a bad controls file must not cost a drafting run
        inputs.add(Path(args.controls_report).resolve())
        selected, _summary = _controlled(rows, root, args.controls_report)
    controlled = [root / r.id for r in rows if r.source == "task"] if args.controls_report else ()
    check_draft_output(args.draft_evals, inputs, map_path, rows, controlled)
    provider, model = args.extract_model
    provider = PROVIDER_ALIASES.get(provider, provider)
    name = f"{provider}/{model}"
    report = _draft_report(graph, rows, root, map_path, name, selected)
    client = LLMClient(model=model, provider=provider, role="draft", cap=spend_cap(args, provider),
                       output_limit_configurable=False)
    key = expectation_key(root) or DEFAULT_KEY
    payload = run_drafts(client, graph, draft_targets(report), rows, root=str(root), model=name, key=key)
    written = _write(payload, args, client, args.draft_evals, KIND, recovery="dokimi-drafts-")
    stopped, failed = written["stopped"], written["failed"]
    stop_message = _stop_message(stopped, written) if stopped else None
    fail_message = (f"{failed} draft call(s) failed; the drafts file keeps the others (see its targets)"
                    if failed else None)
    reason = "; ".join(m for m in (stop_message, fail_message) if m) or None
    check = written["self_check"]
    print(f"Drafts: {check['kept']} kept of {check['checked']} self-checked ({_rate(check['hit_rate'])}); "
          f"written to {args.draft_evals}", file=sys.stderr)
    if args.json:
        limits = [{"code": _LIMIT_CODES[stopped], "text": stop_message}] if stopped in _LIMIT_CODES else []
        emit_leaf("eval draft-evals", written, status=_status(stopped, failed), verdict=None, reason=reason,
                  limits=limits, artifacts={"drafts": args.draft_evals}, cost=cost_block(client, args.max_usd))
    if reason:
        print(f"Error: {reason}", file=sys.stderr)
    _exit(stopped, failed)


def register(eval_sub) -> None:
    """Add ``eval draft-evals`` to the ``eval`` group."""
    from dokimi.commands._shared import judge_ref as model_ref
    from dokimi.commands.novelty_run import add_spend_cap
    # the model the experiments measured (issue #331); the judge default is another model
    default = "amazon-bedrock/us.anthropic.claude-sonnet-5-5"
    p = eval_sub.add_parser(
        "draft-evals",
        help="Draft evals for the uncovered core and rare_critical nodes of a need graph, each kept only when the "
             "mapper maps it back to its node (model calls)",
    )
    p.add_argument("evals", help="evals.json, a skill directory (evals/evals.json) or a tasks root, as for eval coverage")
    p.add_argument("--graph", required=True, help="need_graph.v1 file, as for eval coverage")
    p.add_argument("--map", default=None, metavar="FILE",
                   help="coverage_map.v1 sidecar that eval coverage wrote (default: coverage-map.json beside the graph); "
                        "read only. Every eval must be mapped to this graph by --extract-model first")
    p.add_argument("--draft-evals", required=True, metavar="OUT", dest="draft_evals",
                   help="Write the drafts (eval_drafts.v1, labelled draft) here. Never your evals or the map. "
                        "Refused before any model call when it cannot be written")
    p.add_argument("--extract-model", type=model_ref, default=model_ref(default), dest="extract_model",
                   metavar="PROVIDER/MODEL",
                   help=f"Drafting and self-check model; use the model eval coverage mapped with (default: {default})")
    add_spend_cap(p)
    cli_flags.add(p, "usage_evidence", "--controls-report",
                  help="Draft only for the tasks whose matching checker passed both controls, as eval coverage does")
    p.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout")
    p.set_defaults(func=cmd_eval_draft_evals, emits_cli_output=True, cli_kind="eval draft-evals")
