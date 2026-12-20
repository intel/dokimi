# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval coverage``: coverage of a need graph by the evals, mapped by dokimi into a sidecar (#331)."""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from dokimi.eval_coverage import EvalRow
    from dokimi.eval_coverage_map import Built
    from dokimi.novelty.client import LLMClient

from dokimi import cli_flags
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE
from dokimi.files import InputError

METRICS = ("weighted", "core_rare_critical", "rare_critical")
DRAW_COUNTS = (1, 3, 5)


def _floor(value: str) -> tuple[str, float]:
    metric, sep, number = value.rpartition("=")
    metric = metric if sep else "weighted"
    if metric not in METRICS:
        raise argparse.ArgumentTypeError(f"metric must be one of {', '.join(METRICS)}, got {metric!r}")
    try:
        floor = float(number)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a number, got {number!r}") from None
    if not 0.0 <= floor <= 1.0:
        raise argparse.ArgumentTypeError(f"must lie in 0-1, got {floor}")
    return metric, floor


def _draws(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected 1, 3 or 5, got {value!r}") from None
    if number not in DRAW_COUNTS:
        raise argparse.ArgumentTypeError(f"expected 1, 3 or 5, got {number}")
    return number


def _correction(value: str) -> tuple[str, list[str]]:
    """``ID=n1,n2`` (an empty right side says the eval grades no node)."""
    eval_id, sep, nodes = value.rpartition("=")  # node ids have no '=', eval ids may
    if not sep or not eval_id.strip():
        raise argparse.ArgumentTypeError(f"expected ID=n1,n2, got {value!r}")
    # order-preserving dedupe: a repeated node would fail the map's uniqueItems after the paid calls
    return eval_id.strip(), list(dict.fromkeys(n.strip() for n in nodes.split(",") if n.strip()))


def _below(report: dict, floors: list[tuple[str, float]]) -> list[str]:
    from dokimi.eval_coverage import exact_shares

    exact = exact_shares(report)
    out = []
    for metric, floor in floors:
        share = exact[metric]
        if share is None:  # nothing of that class in the graph: the floor cannot be met
            out.append(f"{metric} coverage n/a < {floor:.6f}")
        elif share < floor:
            out.append(f"{metric} coverage {share:.6f} < {floor:.6f}")
    return out


def _same_file(source: Path, target: Path) -> bool:
    try:
        return source.samefile(target)
    except OSError:  # a destination need not exist yet
        return False


def _overlaps_directory(paths: tuple[Path, ...], directories: set[Path]) -> bool:
    return any(path.is_relative_to(directory) for path in paths for directory in directories)


def _refuse_over(target: str, label: str, inputs: set[Path], verifier_dirs: set[Path]) -> None:
    """Exit 2 when ``target`` cannot be resolved (a symlink loop) or would overwrite an input."""
    try:
        path = Path(target)
        rejected = path.with_name(path.name + ".rejected")
        outputs = {path.resolve(), rejected.resolve()}
        clobbers = bool(outputs & inputs) or any(_same_file(p, source) for p in outputs for source in inputs)
        parent = path.parent.resolve()
        in_verifier = _overlaps_directory((*outputs, parent / path.name, parent / rejected.name), verifier_dirs)
    except (OSError, RuntimeError, ValueError) as exc:  # a symlink loop: Python 3.11/3.12 raise RuntimeError
        raise InputError(f"cannot resolve {target}: {exc}") from exc
    if clobbers:
        raise InputError(f"{label} would overwrite an input file: {target}")
    if in_verifier:
        raise InputError(f"{label} must be outside the verifier directories: {target}")


def _controlled(rows, root: Path, path: str):
    from dokimi.agent_run.controls import source_summary, task_control_digest
    from dokimi.artifacts import load_artifact

    try:
        data = load_artifact("eval_controls", Path(path))
        passed: dict[str, dict[str, dict]] = {}
        for row in data["tasks"]:
            if row["status"] == "PASS" and "task_digest" in row:
                passed.setdefault(row["task"], {})[row["task_digest"]] = row
        approved = []
        matched = {}
        for entry in rows:
            if entry.source != "task":
                continue
            task = (root / entry.id).resolve(strict=True)
            evidence = passed.get(task.name)
            if evidence is None:
                continue
            row = evidence.get(task_control_digest(task))
            if row is not None:
                approved.append(entry)
                matched[task] = row
    except (OSError, RuntimeError, ValueError) as exc:
        raise InputError(f"cannot validate controls report: {exc}") from exc
    kept = {(e.source, e.id) for e in approved}
    summary = {"record": path, "excluded": len(rows) - len(approved), **source_summary(list(matched.values()))}
    return kept, summary


def _resolve_corrections(pairs, rows, graph: dict) -> dict[tuple[str, str], list[str]]:
    nodes = {n["id"] for n in graph["nodes"]}
    out: dict[tuple[str, str], list[str]] = {}
    for eval_id, chosen in pairs:
        matches = [r for r in rows if r.id == eval_id]
        if not matches:
            raise InputError(f"--set: no eval or task with id {eval_id!r}")
        if len(matches) > 1:
            raise InputError(f"--set: {eval_id!r} names more than one eval ({', '.join(m.source for m in matches)})")
        unknown = [n for n in chosen if n not in nodes]
        if unknown:
            raise InputError(f"--set {eval_id}: no node {', '.join(unknown)} in the graph")
        out[(matches[0].source, matches[0].id)] = chosen
    return out


def _inputs(args: argparse.Namespace):
    """The evals root, graph, rows and map path, checked: an unreadable or duplicated input is an input error."""
    from dokimi.eval_coverage import load_graph, read_eval_rows
    from dokimi.eval_coverage_map import default_map_path

    root = Path(args.evals)
    try:
        present = root.exists()
    except OSError as exc:  # an evals directory this user cannot stat
        raise InputError(f"cannot read {root}: {exc.strerror or exc}") from exc
    if not present:
        raise InputError(f"{root} does not exist")
    graph_path = Path(args.graph)
    try:
        graph = load_graph(graph_path)
        rows = read_eval_rows(root)
        map_path = Path(args.map) if args.map else default_map_path(graph_path)
    except (OSError, RuntimeError, ValueError) as exc:
        raise InputError(str(exc)) from exc
    if not rows:
        raise InputError(f"no evals.json rows or tasks under {root}")
    keys = [(r.source, r.id) for r in rows]
    dupes = sorted({k[1] for k in keys if keys.count(k) > 1})
    if dupes:
        raise InputError(f"duplicate eval ids under {root}: {', '.join(dupes)}")
    return root, graph, graph_path, rows, map_path


def _check_outputs(args: argparse.Namespace, root: Path, rows: list[EvalRow], map_path: Path, graph_path: Path) -> None:
    """Validate both destinations before the mapper can incur any cost."""
    from dokimi.commands._output import check_artifact_output
    from dokimi.eval_coverage import input_files

    inputs = {graph_path.resolve(), *input_files(root, rows)}
    if args.controls_report:
        inputs.add(Path(args.controls_report).resolve())
        from dokimi.agent_run.controls import refuse_control_output

        tasks = [root / e.id for e in rows if e.source == "task"]
        refuse_control_output(map_path, tasks, "--map")
        if args.out:
            refuse_control_output(Path(args.out), tasks, "--out")
        if args.draft_evals:
            refuse_control_output(Path(args.draft_evals), tasks, "--draft-evals")
    verifier_dirs = {directory for row in rows for directory in row.verifier_dirs}
    drafts = {Path(args.draft_evals).resolve()} if args.draft_evals else set()
    if args.draft_evals:
        _refuse_over(args.draft_evals, "--draft-evals", inputs | {map_path.resolve()}, verifier_dirs)
    _refuse_over(str(map_path), "--map", inputs | drafts, verifier_dirs)
    if args.out:
        rejected_map = map_path.with_name(map_path.name + ".rejected").resolve()
        _refuse_over(args.out, "--out", inputs | {map_path.resolve(), rejected_map} | drafts, verifier_dirs)
    check_artifact_output(str(map_path), label="--map", keep_parents=False)
    if args.out:
        check_artifact_output(args.out, label="--out", keep_parents=False)
    if args.draft_evals:
        check_artifact_output(args.draft_evals, label="--draft-evals", keep_parents=False)


def _emit_write_error(args: argparse.Namespace, client: LLMClient, exc: Exception, code: str) -> None:
    if args.json:
        from dokimi import cli_output
        from dokimi.novelty.cost import cost_block

        args_doc = cli_output.error_document(
            "eval coverage", code, str(exc), run_id=cli_output.current_run_id(), reason=str(exc),
            cost=cost_block(client, args.max_usd),
        )
        if code == "input":
            args_doc["next"] = cli_output.input_help_steps(cli_output.input_help_argv(args))
        cli_output.emit(args_doc)


def _publish_map(path: Path, built: Built, args: argparse.Namespace, client: LLMClient) -> None:
    from dokimi.artifacts import ArtifactValidationError
    from dokimi.eval_coverage_map import write_map

    entries = built.entries + built.kept
    try:
        write_map(path, entries, built.pending)
    except OSError as exc:
        try:
            recovery = Path(tempfile.mkdtemp(prefix="dokimi-coverage-")) / path.name
            write_map(recovery, entries, built.pending)
        except (OSError, ArtifactValidationError) as fallback:
            diagnostic = f"could not save a recovery map: {fallback}"
        else:
            diagnostic = f"map saved to {recovery}; pass it to --map to resume"
        error = InputError(f"cannot write --map {path}: {exc.strerror or exc}. {diagnostic}")
        _emit_write_error(args, client, error, "input")
        raise error from exc
    except ArtifactValidationError as exc:
        _emit_write_error(args, client, exc, "infra")
        raise


def _map(args: argparse.Namespace, graph, rows, map_path: Path):
    """Map the rows that need it (one model call each) and write the map; returns the built run and the client."""
    from dokimi.eval_coverage_map import build, read_map, read_pending
    from dokimi.llm import PROVIDER_ALIASES
    from dokimi.novelty.client import LLMClient
    from dokimi.novelty.cost import spend_cap

    try:
        previous, pending = read_map(map_path), read_pending(map_path)
    except (OSError, ValueError) as exc:
        raise InputError(str(exc)) from exc
    corrections = _resolve_corrections(args.set or [], rows, graph)
    provider, model = args.extract_model
    provider = PROVIDER_ALIASES.get(provider, provider)
    client = LLMClient(model=model, provider=provider, role="map", cap=spend_cap(args, provider),
                       output_limit_configurable=False)
    built = build(graph, rows, previous, client=client, model=f"{provider}/{model}", draws=args.draws,
                  corrections=corrections, pending=pending)
    _publish_map(map_path, built, args, client)
    spend = client.spend()
    if spend.calls:
        print(f"Mapped {built.mapper['mapped']} eval(s) with {spend.calls} model call(s), "
              f"${spend.spent_usd:.4f}", file=sys.stderr)
    return built, client


def _measure(args: argparse.Namespace):
    """The report, the client and the mapper's run (its failed rows, and the stop error of a permanent stop)."""
    from dokimi.eval_coverage import coverage_report, graph_digest
    from dokimi.eval_coverage_map import mappings

    root, graph, graph_path, rows, map_path = _inputs(args)
    _check_outputs(args, root, rows, map_path, graph_path)
    selected = {(r.source, r.id) for r in rows}
    controls = None
    if args.controls_report:  # before any paid call: a bad controls file must not cost a mapping run
        selected, controls = _controlled(rows, root, args.controls_report)
    built, client = _map(args, graph, rows, map_path)
    entries = [e for e in built.entries if (e["source"], e["id"]) in selected]
    report = coverage_report(
        graph, mappings(entries), str(root),
        map_info={"file": map_path.name, "entries": len(built.entries), "graph_digest": graph_digest(graph)},
        mapper=built.mapper)
    if controls is not None:
        report["controls"] = controls
    return report, client, built, graph, rows, root


def _write(payload: dict, args: argparse.Namespace, client: LLMClient, out: str,
           kind: str = "eval_coverage") -> dict:
    from dokimi.artifacts import ArtifactValidationError, save_artifact

    try:
        return save_artifact(kind, payload, Path(out))
    except OSError as exc:
        error = InputError(f"cannot write {out}: {exc.strerror or exc}")
        _emit_write_error(args, client, error, "input")
        raise error from exc
    except ArtifactValidationError as exc:
        _emit_write_error(args, client, exc, "infra")
        raise


def _draft(args: argparse.Namespace, graph, rows, root: Path, report: dict, client) -> dict:
    """Draft the uncovered core and rare_critical nodes into ``--draft-evals``; the written payload."""
    from dokimi.eval_drafts import KIND, draft_targets, run_drafts
    from dokimi.llm import PROVIDER_ALIASES

    provider, model = args.extract_model
    name = f"{PROVIDER_ALIASES.get(provider, provider)}/{model}"
    payload = run_drafts(client, graph, draft_targets(report), rows, root=str(root), model=name)
    return _write(payload, args, client, args.draft_evals, KIND)


_LIMIT_CODES = {"call_cap": "max_calls", "spend_cap": "max_usd"}  # the stops a named cap made
_STOP_REASONS = {"call_cap": "--max-calls cap", "spend_cap": "--max-usd cap",
                 "no_price": "call with no known price", "stopped": "stop signal"}


def _failure_message(failed: list[dict]) -> str:
    names = ", ".join(f"{f['source']} eval {f['id']!r} ({f['reason']})" for f in failed)
    return (f"{len(failed)} eval(s) could not be mapped: {names}; the map keeps the others and the report is "
            "partial. Rerun to map only these")


def _permanent_message(unmapped: int, stop_error: str | None) -> str:
    return (f"a permanent error stopped the run with {unmapped} eval(s) unmapped ({stop_error or 'provider error'}); "
            "the map keeps the mapped evals and the report is partial; fix the provider error and rerun to map "
            "the unmapped evals")


def _draft_stop_message(drafts: dict) -> str | None:
    from dokimi.novelty.routing_stop import PERMANENT_REASON

    stopped = drafts["stopped"]
    if not stopped:
        return None
    if stopped == PERMANENT_REASON:
        return (f"a permanent error stopped the drafting ({drafts['stop_error'] or 'provider error'}) with "
                f"{drafts['not_attempted']} target(s) not attempted; fix the provider error and rerun: a rerun drafts every "
                f"target again and replaces the drafts file")
    return (f"the drafting stopped at the {_STOP_REASONS.get(stopped, stopped)} with {drafts['not_attempted']} "
            "target(s) not attempted; raise the cap and rerun: a rerun drafts every target again and replaces the drafts file")


def _draft_failure_message(drafts: dict) -> str | None:
    if not drafts["failed"]:
        return None
    return f"{drafts['failed']} draft call(s) failed; the drafts file keeps the others (see its targets)"


def _stop_message(stopped: str | None, unmapped: int, stop_error: str | None) -> str | None:
    from dokimi.novelty.routing_stop import PERMANENT_REASON

    if stopped == PERMANENT_REASON:
        return _permanent_message(unmapped, stop_error)
    if stopped:
        return (f"the run stopped at the {_STOP_REASONS.get(stopped, stopped)} with {unmapped} eval(s) "
                "unmapped; the map keeps the mapped evals and the report is partial. Rerun to map only the "
                "unmapped evals")
    return None


def _status(stops: list, failing: bool) -> str:
    from dokimi.novelty.routing_stop import PERMANENT_REASON

    if PERMANENT_REASON in stops:
        return "partial"
    if any(stops):
        return "budget_stopped"
    return "partial" if failing else "complete"


def _limits(pairs: list[tuple[str | None, str | None]]) -> list[dict]:
    """A limit entry for each stop a named cap made, with the message that names it."""
    return [{"code": _LIMIT_CODES[stop], "text": text} for stop, text in pairs if stop in _LIMIT_CODES]


def _exit(stops: list, failing: bool, below: list[str]) -> None:
    from dokimi.novelty.routing_stop import PERMANENT_REASON

    if PERMANENT_REASON in stops:
        sys.exit(EXIT_FAILURE)
    if below:  # a floor failure on a whole map outranks a draft-stage budget stop
        print("FAIL: " + "; ".join(below), file=sys.stderr)
        sys.exit(EXIT_FAILURE)
    if any(stops):
        sys.exit(EXIT_INCONCLUSIVE)
    if failing:
        sys.exit(EXIT_FAILURE)


def _maybe_draft(args: argparse.Namespace, graph, rows, root: Path, report: dict, client, partial: bool):
    """The drafts (or None) and the note for why none were written."""
    if not args.draft_evals:
        return None, None
    if partial:  # drafts check against a whole map: a partial one makes no drafts
        return None, "drafts not written: the map is partial; rerun to map every eval, then draft"
    return _draft(args, graph, rows, root, report, client), None


def cmd_eval_coverage(args: argparse.Namespace) -> None:
    """Print the report. Exit 1 when a permanent provider error stopped the run (no key, unknown model, auth: the
    provider needs fixing before a rerun), 3 when a budget stop ended the run (a partial report; the rerun maps the
    rest; the budget-stop code of docs/quickstart.md), 1 when the mapper or a draft call failed on an item (a partial
    report) or a floor failed, 2 on an unreadable input.
    """
    from dokimi.cli_output import emit_leaf
    from dokimi.eval_coverage import render_markdown
    from dokimi.novelty.cost import cost_block

    report, client, built, graph, rows, root = _measure(args)
    if args.out:
        report = _write(report, args, client, args.out)
    failed = built.failed
    stopped = report["mapper"]["stopped"]
    drafts, draft_note = _maybe_draft(args, graph, rows, root, report, client, bool(stopped or failed))
    if not args.json:
        print(render_markdown(report))
    d_stopped = drafts["stopped"] if drafts else None
    d_failed = drafts["failed"] if drafts else 0
    partial = bool(stopped or failed)  # a floor is not judged on a partial map; the drafts do not change that
    floors = args.min or ([("weighted", 0.7)] if args.controls_report else [])
    below = [] if partial else _below(report, floors)
    stop_message = _stop_message(stopped, report["mapper"]["unmapped"], built.stop_error)
    draft_stop = _draft_stop_message(drafts) if drafts else None
    messages = [stop_message, _failure_message(failed) if failed else None, draft_stop,
                _draft_failure_message(drafts) if drafts else None, draft_note]
    reason = "; ".join(m for m in messages if m) or None
    stops = [stopped, d_stopped]
    if args.json:
        emit_leaf("eval coverage", report, status=_status(stops, bool(failed or d_failed)),
                  verdict=None if partial else ("fail" if below else "pass"), reason=reason,
                  limits=_limits([(stopped, stop_message), (d_stopped, draft_stop)]),
                  artifacts={"drafts": args.draft_evals} if drafts else None,
                  cost=cost_block(client, args.max_usd))
    if drafts:
        print(f"Drafts: {drafts['self_check']['kept']} kept of {drafts['self_check']['checked']} self-checked "
              f"({_rate(drafts['self_check']['hit_rate'])}); written to {args.draft_evals}", file=sys.stderr)
    if reason:
        print(f"Error: {reason}", file=sys.stderr)
    _exit(stops, bool(failed or d_failed), below)


def _rate(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def register(eval_sub) -> None:
    """Add ``eval coverage`` to the ``eval`` group."""
    from dokimi.commands._shared import judge_ref as model_ref
    from dokimi.commands.novelty_run import add_spend_cap
    # the model the experiments measured (issue #331); the judge default is another model
    default = "amazon-bedrock/us.anthropic.claude-sonnet-5-5"
    p = eval_sub.add_parser(
        "coverage",
        help="Coverage of a need graph by the evals, mapped into a dokimi-owned sidecar (model calls for new rows)",
    )
    p.add_argument("evals", help="evals.json, a skill directory (evals/evals.json) or a tasks root")
    p.add_argument("--graph", required=True,
                   help="need_graph.v1 file (a novelty need graph is valid as written)")
    p.add_argument("--map", default=None, metavar="FILE",
                   help="coverage_map.v1 sidecar read and written by dokimi "
                        "(default: coverage-map.json next to the graph). Never a user file")
    p.add_argument("--set", type=_correction, action="append", metavar="ID=n1,n2",
                   help="Record a person's mapping of eval ID to these nodes (confirmed_by: user); kept while "
                        "the eval and graph do not change. Repeatable")
    p.add_argument("--draws", type=_draws, default=1,
                   help="Mapper draws per eval, majority vote (1, 3 or 5; default 1)")
    p.add_argument("--extract-model", type=model_ref, default=model_ref(default), dest="extract_model",
                   metavar="PROVIDER/MODEL", help=f"Mapper model (default: {default})")
    add_spend_cap(p)
    p.add_argument("--out", default=None, help="Write the eval_coverage.v2 artifact here")
    p.add_argument("--draft-evals", default=None, metavar="OUT", dest="draft_evals",
                   help="Write draft evals (eval_drafts.v1, labelled draft) for the uncovered core and rare_critical "
                        "nodes here; each is kept only when the mapper maps it back to its node. Paid, within the "
                        "spend cap. Your evals are never written")
    p.add_argument("--min", type=_floor, action="append", metavar="[METRIC=]X",
                   help="Exit 1 when a coverage figure is below X (0-1) or n/a (the graph has no "
                        "node of that class); METRIC is weighted (default), core_rare_critical or "
                        "rare_critical. Repeatable")
    cli_flags.add(p, "usage_evidence", "--controls-report", help="Count only tasks whose matching checker passed both controls (weighted floor: 0.7 by default)")
    p.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout")
    p.set_defaults(func=cmd_eval_coverage, emits_cli_output=True, cli_kind="eval coverage")
