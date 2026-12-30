# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""novelty subcommand group: what does this artifact add to this model?

Standalone by design. `content novelty analyze` needs an artifact and a model — no question set,
no task suite, no benchmark run — because the first user is an author editing a skill,
not a CI job. The pieces (`content novelty atoms|probe`, `content shorten`, `view`) exist so an
expensive stage can be paid for once and reused.
"""

from __future__ import annotations

import argparse
import functools
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from dokimi.commands._output import check_artifact_output
from dokimi.commands.inputs import placebo_text_for_arms_or_exit
from dokimi.commands.novelty_run import (attach_panel, exit_if_analyze_partial,
                                         judge2_client, panel_clients, save_panel_verdicts, stamp,
                                         usable_cache_dir)
from dokimi.exit_codes import EXIT_USAGE
from dokimi.files import InputError
from dokimi.commands.novelty_flags import arms_from_spec, bundle_from_args, settings_from_args


def cmd_novelty_analyze(args: argparse.Namespace) -> None:
    """`content novelty analyze`, and with --json its cli_output.v1 document (the human output then goes to stderr)."""
    if not getattr(args, "json", False):
        _novelty_analyze(args, {})
        return
    from dokimi import cli_output
    from dokimi.novelty.client import SpendCapReached

    state: dict = {}
    stop: SystemExit | None = None
    try:
        with cli_output.quiet_stdout():
            _novelty_analyze(args, state)
    except SystemExit as exc:
        stop = exc
    except SpendCapReached as exc:  # what stops_at_cap says of it, so the document reports the same exit
        stop = SystemExit(f"{exc}; nothing was written")
    except Exception as exc:  # keep the recorded spend even if the analysis never built a payload
        cost = _spent_so_far(args, state)
        if cost["calls"] or "payload" in state:
            cli_output.emit(cli_output.write_failure_document(
                "content novelty analyze", exc, cost,
                help_argv=cli_output.input_help_argv(args), subjects=[{"subject": args.artifact, "verdict": None}],
                artifacts={"out": str(state["out"])} if state.get("saved") else None))
        raise
    _emit_analyze(args, state, stop)
    if stop is not None:
        raise stop


def _spent_so_far(args: argparse.Namespace, state: dict) -> dict:
    """The cost of the run so far: the calls its clients made (the judge2 regrade included), if they were built."""
    from dokimi import cli_output
    from dokimi.novelty.client import total_spend

    if "clients" not in state:
        return cli_output.cost_of(cap_usd=args.max_usd)
    return cli_output.cost_from_spend(total_spend(state["clients"]), cap_usd=args.max_usd)


def _emit_analyze(args: argparse.Namespace, state: dict, stop: SystemExit | None) -> None:
    """The document: the estimate under --dry-run, the saved run (complete, or the stop that kept it). An input
    error has no state: it propagates to cli.py, which writes its document."""
    from dokimi import cli_output
    from dokimi.commands.novelty_routing_report import PartialStop

    kind = "content novelty analyze"
    if "estimate" in state:
        cli_output.emit_estimate(kind, {"dry_run": True, "estimate": state["estimate"]}, cap_usd=args.max_usd)
        return
    subjects = [{"subject": args.artifact, "verdict": None}]
    if "payload" not in state:  # nothing was saved: an input error (exit 2) goes to cli.py, which names its next step
        if stop is not None and stop.code != 2:
            cli_output.emit(cli_output.envelope(kind, run_id=cli_output.current_run_id(), status="failed",
                                                reason=str(stop) or type(stop).__name__, subjects=subjects,
                                                cost=_spent_so_far(args, state)))
        return
    payload = state["payload"]
    spent = payload.get("cost") or {}
    # the clients' calls, judge2 regrade included (payload["cost"] leaves judge2 out)
    cost = _spent_so_far(args, state) if "clients" in state else cli_output.cost_of(
        spent_usd=spent.get("usd"), calls=spent.get("llm_calls", 0), cap_usd=args.max_usd)
    path = stop.path if isinstance(stop, PartialStop) and state["partial"] else None
    if not state["partial"]:
        path = state["out"]
    artifacts = {"out": str(path), **({"copy": str(state["copy"])} if state.get("copy") else {})}
    fields: dict[str, Any] = {"cost": cost, "artifacts": artifacts if path is not None else None,
                              "subjects": subjects}
    if stop is None:
        cli_output.emit_leaf(kind, payload, **fields)
    else:
        cli_output.emit(cli_output.stop_document(kind, payload, stop,
                                                 limit_code=cli_output.limit_code_of(payload, stop), **fields))


def _novelty_analyze(args: argparse.Namespace, state: dict) -> None:
    """Run the full pipeline over one artifact and write the novelty artifact + views: in the run directory
    --out-dir (commands/novelty_rundir.py), else in results/novelty/<artifact> and at --out."""
    from dokimi.novelty import cost
    from dokimi.novelty.analyze import AnalyzeConfig
    from dokimi.commands.novelty_budget import (
        analyze_failed_calls,
        exit_if_calls_failed,
        print_estimate_only,
        print_run_estimate,
    )
    from dokimi.commands.novelty_rundir import analyze_in_run, analyze_plan, refuse_run_files
    from dokimi.novelty import cli_preset

    cli_preset.apply(args)
    artifact_bundle = bundle_from_args(args)
    settings = settings_from_args(args)
    record = settings.tier_record()
    if record:
        print(f"Tier `{args.tier}`: " + ", ".join(
            f"{k}={v}" for k, v in sorted(settings.values.items())), file=sys.stderr)
        for line in record["forfeits"]:
            print(f"  forfeits: {line}", file=sys.stderr)
        if record["overrides"]:
            print(f"  overridden by flags: {sorted(record['overrides'])}", file=sys.stderr)

    if args.estimate_only:
        state["estimate"] = print_estimate_only(args, settings, artifact_bundle.text, cost.estimate_usd)  # --json
        return
    refuse_run_files(args)  # a taken --out-dir or a bad --out copy: exit 2 before the first paid call
    cache_dir = usable_cache_dir(args.cache_dir)
    print_run_estimate(args, settings, artifact_bundle.text, cost.estimate_usd)

    placebo_text = placebo_text_for_arms_or_exit(args.placebo_text, arms_from_spec(args.arms))
    extractor, answerer, judge = cost.clients(args)
    panel = panel_clients(args, cost.client)
    judge2 = judge2_client(args, answerer, judge, cost.client, panel)
    roles = {"extractor": extractor, "answerer": answerer, "judge": judge, "panel": panel, "judge2": judge2}
    # The clients are kept for --json: a stop before the payload still reports the calls the run made
    state["clients"] = [extractor, answerer, judge, *panel, *([judge2] if judge2 is not None else [])]
    config = AnalyzeConfig(
        artifact_ref=args.artifact,
        artifact_kind=artifact_bundle.kind,
        name=artifact_bundle.name,
        description=artifact_bundle.description,
        frontmatter=artifact_bundle.frontmatter,
        arms=arms_from_spec(args.arms),
        budgets=tuple(args.budgets),
        concurrency=args.concurrency,
        allow_self_judge=args.allow_self_judge,
        placebo_text=placebo_text, context_framing=args.context_framing,
        cache_dir=cache_dir,
        seed=args.seed,
        include_resources=args.include_resources,
        resource_roles=tuple(args.resource_roles) if args.resource_roles else None,
        **settings.config_fields(),
    )
    _check_judges(args, config, roles)  # what analyze refuses first, refused before a run directory is made
    run_analysis = functools.partial(_run_analysis, args, artifact_bundle, config, roles)
    save = functools.partial(_save_analysis, args, state, artifact_bundle, config, roles)
    if args.out_dir is None:
        out_json = Path(args.out_json) if args.out_json else default_dir(args.artifact) / "novelty.json"
        result = run_analysis()
        saved = save(result, out_json, view_dir=default_dir(args.artifact))
    else:
        result, saved = analyze_in_run(args, analyze_plan(args, config, artifact_bundle, roles), run_analysis, save,
                                       lambda: state.get("judge2_stop"))
        state["copy"] = saved.get("copy")
    for label, path in saved.items():
        if path is not None:
            print(f"OK Saved {label + ':':<18}{path}")
    _print_headline(result.artifact)
    exit_if_calls_failed(analyze_failed_calls(result), saved["novelty artifact"], state.get("judge2_stop"))


def _check_judges(args: argparse.Namespace, config, roles: dict) -> None:
    """Refuse the judges as analyze does before its first call (a judge that is the answering model, one model
    twice in the panel, an unknown --judge-aggregate): exit 2."""
    from dokimi.novelty import measure, panel_grade

    try:
        panel_grade.check_judges((roles["judge"], *roles["panel"]), args.judge_aggregate,
                                 lambda member: measure.check_self_judge(member, roles["answerer"],
                                                                         config.allow_self_judge))
    except measure.SelfJudgeError as exc:  # the judge is the answering model: the flags contradict
        raise InputError(str(exc)) from exc


def _run_analysis(args: argparse.Namespace, artifact_bundle, config, roles: dict):
    """The analysis (``AnalyzeResult``); a model failure under way exits 1."""
    # Import the symbols, not the module: the package re-exports `analyze` as the
    # function, which shadows the submodule of the same name.
    from dokimi.novelty.analyze import analyze
    from dokimi.novelty.atoms import ExtractionError
    from dokimi.novelty.measure import SelfJudgeError

    try:
        return analyze(artifact_bundle.text, config,
                       extractor=roles["extractor"], answerer=roles["answerer"], judge=roles["judge"],
                       artifact_bundle=artifact_bundle,
                       panel=roles["panel"], aggregate=args.judge_aggregate)
    except SelfJudgeError as exc:  # the judge is the answering model: the flags contradict
        raise InputError(str(exc)) from exc
    except (ExtractionError, ValueError) as exc:  # a model failure under way
        raise SystemExit(str(exc)) from None


def _save_analysis(args: argparse.Namespace, state: dict, artifact_bundle, config, roles: dict, result,
                   out_json: Path, *, view_dir: Path | None = None) -> dict[str, Path | None]:
    """Write the novelty artifact at ``out_json``, the files beside it and the view in ``view_dir`` (default:
    beside it); return them by the name the output gives them, a file not written None. A run the cap stopped
    keeps its partial file instead and exits (exit_if_analyze_partial)."""
    from dokimi.artifacts import save_artifact
    from dokimi.commands._output import write_report_text
    from dokimi.novelty.atom_verdicts import save_atom_verdicts, save_run_atoms
    from dokimi.novelty.report import (
        render_annotated_html,
        render_annotated_markdown,
        render_novelty_markdown,
    )

    extractor, answerer = roles["extractor"], roles["answerer"]
    state.update(payload=result.artifact, partial=bool(result.partial), out=out_json)  # kept for --json
    exit_if_analyze_partial(result, out_json)  # a run the cap stopped keeps what it paid for
    # the second judge's stop exits 1 or 3 once the files are written (#2035); the caller reads it
    state["judge2_stop"] = stamp(result.artifact, args, result.measure_result, answerer=answerer,
                                 judge=roles["judge"], judge2=roles["judge2"])
    save_artifact("novelty", result.artifact, out_json)
    state["saved"] = True  # novelty.json is this run's from here on (a failed write names no file)
    verdicts_path = save_panel_verdicts(result, out_json)
    atom_verdicts_path = save_atom_verdicts(result, out_json)
    atoms_path = save_run_atoms(result, out_json, extractor=extractor.model,
                                extractor_provider=extractor.provider, cap=config.max_atoms,
                                bundle=artifact_bundle.summary())
    out_md = out_json.with_suffix(".md")
    write_report_text(out_md, render_novelty_markdown(result.artifact))
    title = f"{artifact_bundle.name or args.artifact} × {answerer.model}"
    view_path = (view_dir or out_json.parent) / ("annotated.html" if args.view_format == "html" else "annotated.md")
    render = render_annotated_html if args.view_format == "html" else render_annotated_markdown
    write_report_text(view_path, render(result.attributions, title=title))
    return {"novelty artifact": out_json, "novelty report": out_md, "annotated view": view_path,
            "judge verdicts": verdicts_path, "atom verdicts": atom_verdicts_path, "atoms": atoms_path}


def run_paid_leaf(args: argparse.Namespace, kind: str, body: Callable[[argparse.Namespace, dict], None]) -> None:
    """Run a paid novelty leaf. With ``--json`` its stdout is one cli_output.v1 document (#94 F2).

    ``body(args, state)`` records what the document needs in ``state``: ``clients`` (every client the run built,
    for its cost), ``payload`` (the data it saved, or would save), ``out`` (its output path) and ``saved`` (True
    once that file is written). A stop the body raises (exit 1 or 3) keeps its payload. An input error (exit 2)
    is not documented here: cli.main writes it with its next step, as for every leaf.
    """
    from dokimi import cli_output
    from dokimi.novelty.client import SpendCapReached

    if not getattr(args, "json", False):
        body(args, {})
        return
    state: dict = {}
    stop: SystemExit | None = None
    try:
        with cli_output.quiet_stdout():
            body(args, state)
    except SystemExit as exc:
        # No failure, or an input refusal (cli.main names its next step). No leaf body raises SystemExit(2)
        # today; the branch keeps such a refusal out of a document of its own if one is added.
        if exc.code in (None, 0, EXIT_USAGE):
            raise
        stop = exc
    except SpendCapReached as exc:  # what stops_at_cap says of it, so the document reports the same exit
        stop = SystemExit(f"{exc}; nothing was written")
    except Exception as exc:  # the calls already paid for stay in the document of the failure
        cost = _spent_so_far(args, state)
        if cost["calls"] or "payload" in state:
            cli_output.emit(cli_output.write_failure_document(
                kind, exc, cost, help_argv=cli_output.input_help_argv(args),
                subjects=_subjects(args), artifacts=_written(state)))
        raise
    _emit_paid(args, kind, state, stop)
    if stop is not None:
        raise stop


def _subjects(args: argparse.Namespace) -> list[dict[str, Any]]:
    return [{"subject": args.artifact, "verdict": None}]


def _written(state: dict, stop: SystemExit | None = None) -> dict[str, Any] | None:
    """``artifacts`` of a paid novelty leaf: the file the run saved, or the partial sidecar a stop kept."""
    from dokimi.commands.novelty_routing_report import PartialStop

    path = stop.path if isinstance(stop, PartialStop) and stop.path is not None else None
    if path is None and state.get("saved"):
        path = state["out"]
    return {"out": str(path)} if path is not None else None


def _emit_paid(args: argparse.Namespace, kind: str, state: dict, stop: SystemExit | None) -> None:
    """The document of a paid novelty leaf: complete, or the stop that kept its payload, or failed with none."""
    from dokimi import cli_output

    if "payload" not in state:  # nothing was saved: a stop with no result is failed, and its message says why
        if stop is not None:
            cli_output.emit(cli_output.envelope(kind, run_id=cli_output.current_run_id(), status="failed",
                                                reason=str(stop) or type(stop).__name__, subjects=_subjects(args),
                                                cost=_spent_so_far(args, state)))
        return
    payload = state["payload"]
    fields: dict[str, Any] = {"cost": _spent_so_far(args, state), "artifacts": _written(state, stop),
                              "subjects": _subjects(args)}
    if stop is None:
        cli_output.emit_leaf(kind, payload, **fields)
    else:
        cli_output.emit(cli_output.stop_document(kind, payload, stop,
                                                 limit_code=cli_output.limit_code_of(payload, stop), **fields))


def cmd_novelty_atoms(args: argparse.Namespace) -> None:
    """Extract atoms and spans only — the expensive stage, cached for reuse. With --json, its cli_output.v1."""
    run_paid_leaf(args, "content novelty atoms", _novelty_atoms)


def _novelty_atoms(args: argparse.Namespace, state: dict) -> None:
    from dokimi.novelty import cost
    from dokimi.commands.novelty_budget import (
        exit_if_calls_failed,
        failed_calls_note,
        fresh_partial_destination,
        save_atoms_run,
        verify_or_partial,
    )
    from dokimi.novelty.atoms import ExtractionError, ExtractionReport, extract_atoms, sample_atoms
    from dokimi.novelty.report import cap_warning
    from dokimi.novelty.spans import segment, span_summary

    artifact_bundle = bundle_from_args(args)
    settings = settings_from_args(args)
    out = Path(args.out) if args.out else default_dir(args.artifact) / "atoms.json"
    check_artifact_output(str(out))  # exit 2 before the first paid call, as probe refuses its --out (#94 F2)
    check_artifact_output(str(fresh_partial_destination(out)))
    extractor = cost.client(args.extract_model or args.model, cost.extractor_provider(args, args.provider), "extractor", args)
    state["clients"] = [extractor]
    spans = segment(artifact_bundle.text)
    cap = settings.values["max_atoms"]
    extraction = ExtractionReport()
    try:
        atoms = extract_atoms(spans, client=extractor, cap=cap, report=extraction)
    except ExtractionError as exc:
        raise SystemExit(str(exc)) from None
    sample = sample_atoms(atoms, spans, cap)  # what the run probes; atoms.json holds every atom
    # The cap warning analyze records; probe and shorten, which read atoms.json, do not repeat it.
    sampled = [cap_warning(extraction.as_dict())] if extraction.sampled else []
    # warnings() leaves out the spans a cap left unread: the exit message names them.
    for warning in extraction.warnings(len(spans)) + sampled:
        print(f"WARNING {warning}", file=sys.stderr)
    partial = extraction.partial  # a cap that stopped extraction keeps what it read
    check_calls: list[str] = []
    if settings.values["verify_faithfulness"] and partial is None:
        partial = verify_or_partial(sample, spans, extractor, check_calls)
    failed = failed_calls_note(extraction, n_spans=len(spans), check_calls=check_calls)
    summary = span_summary(spans, atoms)
    state.update(out=out, payload={"atoms": len(atoms), "sampled": len(sample), "spans": len(spans),
                                   "span_summary": summary, "failed_calls": failed or None, "partial": partial})
    save_atoms_run(atoms, spans, out, partial, failed=failed, extractor=extractor.model,
                   extractor_provider=extractor.provider, cap=cap,
                   bundle=artifact_bundle.summary(), extraction=extraction, sample=sample)
    state["saved"] = True
    print(f"OK Saved {len(atoms)} atoms ({len(sample)} sampled) over {len(spans)} spans: {out}")
    print(json.dumps(summary, indent=2))
    exit_if_calls_failed(failed, out)


def cmd_novelty_probe(args: argparse.Namespace) -> None:
    """Run the paired probes against a saved atom set and print the 2×2. With --json, its cli_output.v1."""
    run_paid_leaf(args, "content novelty probe", _novelty_probe)


def _build_wordings(atoms: list, extractor, paraphrases: int, reversals: bool):
    """The probe set, and the cap that stopped a wording call (or None). The probes accepted before that
    stop are kept in the set, not thrown away: a partial result keeps the paid wordings (#94 F2)."""
    from dokimi.novelty.client import SpendCapReached
    from dokimi.novelty.probes import ProbeSet, build_probe_set

    probe_set = ProbeSet(probes=[])
    try:
        build_probe_set(atoms, client=extractor if paraphrases or reversals else None,
                        paraphrases=paraphrases, reversals=reversals, into=probe_set)
    except SpendCapReached as exc:
        return probe_set, exc
    return probe_set, None


def _probe_measurement(args: argparse.Namespace, atoms: list, text: str, probe_set, wording_stop, *,
                       answerer, judge, panel, placebo_text):
    """The paired measurement of the probes; a cap that stopped the wordings asks no answer, so every planned
    (probe, arm) job is not run and the result says so."""
    from dokimi.novelty.measure import MeasureResult, run_measurement

    arms = arms_from_spec(args.arms)
    if wording_stop is not None:
        return MeasureResult(
            arms=tuple(arms), not_run=len(probe_set.probes) * len(arms),
            stop=(wording_stop.reason, str(wording_stop)), probes=list(probe_set.probes),
            judges=(judge.model, *(m.model for m in panel)),
        )
    try:
        return run_measurement(
            atoms, probe_set.probes, text, answerer=answerer, judge=judge,
            arms=arms, concurrency=args.concurrency,
            allow_self_judge=args.allow_self_judge, seed=args.seed,
            placebo_text=placebo_text, framing=args.context_framing,
            panel=panel, aggregate=args.judge_aggregate,
        )
    except ValueError as exc:  # a model failure under way
        raise SystemExit(str(exc)) from None


def _novelty_probe(args: argparse.Namespace, state: dict) -> None:
    from dokimi.novelty import cost
    from dokimi.commands.novelty_atoms_file import (measured_atoms, sampling_record,
                                                    warn_answer_key, warn_unread)
    from dokimi.novelty.answer_key import parse_answer_key
    from dokimi.commands.novelty_view_inputs import load_checked_atoms
    from dokimi.novelty.answer_key_check import check_answer_key
    from dokimi.novelty.measure import SelfJudgeError, check_self_judge
    from dokimi.novelty.report import build_probe_record
    from dokimi.commands.novelty_budget import (exit_if_calls_failed, failed_calls_note, fresh_partial_destination,
                                                save_probe_measure)
    from dokimi.novelty import cli_preset

    preset = cli_preset.apply(args, report=False)  # roles and refusals now; the warnings once the key is known
    atoms, saved_spans, saved = load_checked_atoms(args.atoms)
    if preset:
        saved_extractor = saved.get("extractor")
        cli_preset.print_report(preset, args.cli_preset, key_saved=True,
                                key_extractor=saved_extractor if isinstance(saved_extractor, str) else None)
    key = parse_answer_key(saved.get("bundle"))  # parsed once at load; the check takes the record
    atoms = measured_atoms(args, atoms, saved, "probe")
    warn_unread(saved_spans, "the atoms probed here leave out whatever those spans assert")
    verdict = check_answer_key(args.artifact, key, source=args.atoms)
    if not verdict.ok:
        raise InputError(verdict.message)
    for note in verdict.notes:
        print(note, file=sys.stderr)
    settings = settings_from_args(args)
    placebo_text = placebo_text_for_arms_or_exit(args.placebo_text, arms_from_spec(args.arms))
    extractor, answerer, judge = cost.clients(args)
    panel = panel_clients(args, cost.client)
    warn_answer_key(saved, answerer, judge)
    try:  # before the paraphrase calls below, which are paid
        for member in (judge, *panel):
            check_self_judge(member, answerer, args.allow_self_judge)
        judge2 = judge2_client(args, answerer, judge, cost.client, panel)
    except SelfJudgeError as exc:
        raise InputError(str(exc)) from exc
    state["clients"] = [extractor, answerer, judge, *panel, *([judge2] if judge2 is not None else [])]
    out = Path(args.out) if args.out else default_dir(args.artifact) / "probes.json"
    state["out"] = out
    check_artifact_output(str(out), replace_read_only=False)  # exit 2 before the first paid call; the record is written in place
    # A run a cap or an error stops writes a new sidecar beside --out: the directory must take one.
    check_artifact_output(str(fresh_partial_destination(out)))
    paraphrases, reversals = settings.values["paraphrases"], settings.values["reversals"]
    probe_set, wording_stop = _build_wordings(atoms, extractor, paraphrases, reversals)
    for kind, row in sorted(probe_set.fidelity.items()):
        if row["rejected"]:
            print(f"WARNING: dropped {row['rejected']} of {row['generated']} generated {kind} "
                  f"wordings that failed the fidelity check "
                  f"({', '.join(f'{r}={n}' for r, n in sorted(row['reasons'].items()))})",
                  file=sys.stderr)
    result = _probe_measurement(args, atoms, verdict.text, probe_set, wording_stop,
                                answerer=answerer, judge=judge, panel=panel, placebo_text=placebo_text)

    payload = build_probe_record(
        artifact_ref=args.artifact, model=answerer.model, judge_model=judge.model,
        probed_bundle=verdict.bundle, atoms_bundle=saved.get("bundle"),
        probe_set=probe_set, measure_result=result,
        sampling=sampling_record(args, atoms, saved), framing=args.context_framing,
    )
    attach_panel(payload, result, args.judge_aggregate, answerer.model)
    judge2_stop = stamp(payload, args, result, answerer=answerer, judge=judge, judge2=judge2)
    state["payload"] = payload
    # A run the cap stopped keeps the answers it paid for, as a partial result (and exits).
    failed = failed_calls_note(probe_set=probe_set, measure_result=result)
    save_probe_measure(payload, out, result, failed)
    state["saved"] = True
    print(f"OK Saved {len(result.runs)} probe runs: {out}")
    for scoring in ("lenient", "strict"):
        row = payload["paired"][scoring]
        print(
            f"{scoring:8s} added {row['added']}  already-knew {row['redundant']}  "
            f"degraded {row['degraded']}  still-missing {row['still_missing']}  "
            f"(n={row['n_paired']})"
        )
    exit_if_calls_failed(failed, out, judge2_stop)


def _write_item_analysis(payload: dict, out: Path) -> None:
    """Write the item analysis to ``out``; two sources that are one once read back exit 2 and write nothing (#1163)."""
    from dokimi.process_io import checked_json_text

    try:
        text = checked_json_text(json.dumps(payload, indent=2))
    except ValueError as exc:
        raise InputError(f"cannot write the item analysis to {out}: {exc}") from exc
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8", errors="replace")


def cmd_novelty_items(args: argparse.Namespace) -> None:
    """Item analysis across saved probe runs: which atoms separate the models."""
    from dokimi.novelty.items import ProbeFileError, item_analysis, load_probe_cells

    try:
        cells, warnings = load_probe_cells(args.probes)
    except ProbeFileError as exc:
        raise InputError(str(exc)) from exc
    for warning in warnings:
        print(f"WARNING: {warning}", file=sys.stderr)

    payload = item_analysis(cells, arm=args.arm)
    if args.out:
        _write_item_analysis(payload, Path(args.out))
        print(f"OK Saved item analysis: {args.out}")

    for scoring in ("lenient", "strict"):
        row = payload["discrimination"][scoring]
        if not row["measured"]:
            print(f"{scoring:8s} discrimination not measured: {row['reason']}")
            continue
        headline = (
            f"{row['n_non_discriminating']} below r={row['min_discrimination']}"
            if row.get("floor_applies")
            else f"floor not applied at {row['n_respondents']} respondents"
        )
        print(f"{scoring:8s} {row['n_atoms']} atoms over {row['n_respondents']} models: "
              f"{headline}, {row['n_negative']} negative, {row['n_undefined']} undefined"
              + (f", {row['n_atoms_dropped']} atoms dropped (not scored by every cell)"
                 if row.get("n_atoms_dropped") else ""))
        scored = [r for r in row["per_atom"] if r["r"] is not None]
        shown = [r for r in scored if r["r"] < 0] or scored[:5]
        if shown:
            label = "negative" if shown and shown[0]["r"] < 0 else f"lowest {len(shown)}"
            print(f"         {label} of {len(scored)} scored:")
            for item in shown[:5]:
                print(f"         {item['atom_id']}  r={item['r']:+.3f}  "
                      f"passed by {item['n_pass']}/{item['n']}")
    for source, agreement in payload["kind_agreement"].items():
        label = f"{agreement['model']} ({Path(source).name})"
        if agreement["agreement"] is None:
            print(f"{label}: kind agreement not measurable (one probe kind per atom)")
        else:
            print(f"{label}: kind agreement {agreement['agreement']:.3f} over "
                  f"{agreement['n_atoms_multi_kind']} atoms asked by several kinds")


def cmd_novelty_shorten(args: argparse.Namespace) -> None:
    """Score shortening candidates on the five axes and optionally write the best one. With --json, its cli_output.v1."""
    run_paid_leaf(args, "content shorten", _novelty_shorten)


def _novelty_shorten(args: argparse.Namespace, state: dict) -> None:
    from dokimi.commands.novelty_atoms_file import (
        measured_atoms, no_candidate_line, score_candidates, warn_unread)
    from dokimi.novelty.artifact import load_artifact_ref
    from dokimi.novelty.answer_key import parse_answer_key
    from dokimi.commands.novelty_view_inputs import load_checked_atoms
    from dokimi.novelty.bundle import entry_point_only
    from dokimi.novelty.retention import error_warning
    from dokimi.novelty.shorten import pick_best
    from dokimi.commands.novelty_budget import exit_if_calls_failed, failed_calls_note

    atoms, spans, saved = load_checked_atoms(args.atoms)
    key = parse_answer_key(saved.get("bundle"))  # parsed once at load; the scorer takes the record
    _kind, _name, _description, frontmatter, _body = load_artifact_ref(args.artifact)
    try:
        spans, atoms, note = entry_point_only(key, spans, atoms)
    except ValueError as exc:
        raise InputError(f"{args.atoms}: {exc}") from exc
    if note:
        print(note, file=sys.stderr)
    warn_unread(spans, "every candidate keeps them, since what they carry is unknown")
    scored = measured_atoms(args, atoms, saved, "shorten")
    candidates, oracle = score_candidates(args, spans, atoms, scored, clients=state.setdefault("clients", []))
    oracle_warning = error_warning(oracle)
    if oracle_warning:
        print(f"WARNING {oracle_warning}", file=sys.stderr)
    print(f"{'strategy':20s} {'budget':>7s} {'tok':>6s} {'know':>6s} "
          f"{'value':>6s} {'prot':>6s} {'lost':>4s} safe")
    for candidate in candidates:
        row = candidate.as_dict()
        print(
            f"{row['strategy']:20s} {row['budget_frac']:7.2f} {row['token_frac']:6.2f} "
            f"{row['knowledge']:6.3f} {row['value']:6.3f} {row['protection']:6.3f} "
            f"{row['dropped_unscored_atoms']:4d} {row['safe']}"
        )
    if args.lexical_only:
        print(
            "NOTE lexical-only oracle: contradictions are invisible to it (0.00 measured "
            "contradiction recall), so `knowledge` here is a floor, not a verdict."
        )
    failed = failed_calls_note(retention_calls=oracle.failed_calls)
    best = pick_best(candidates, require_safe=not args.allow_unsafe)
    state.update(payload={"candidates": [candidate.as_dict() for candidate in candidates],
                          "best": best.as_dict() if best is not None else None,
                          "lexical_only": bool(args.lexical_only), "oracle_errors": oracle.errors,
                          "failed_calls": failed or None})
    if args.out:
        state["out"] = Path(args.out)
    if best is None:
        print(no_candidate_line(candidates, scored, atoms))
        exit_if_calls_failed(failed, None)
        return
    print(
        f"Best safe candidate: {best.strategy} @ {best.budget_frac} → {best.token_frac} tokens, "
        f"knowledge {best.knowledge}, protection {best.protection}"
        + (f" (knowledge under-counted: {oracle.errors} adjudications got no usable verdict)"
           if oracle.errors else "")
    )
    if args.out:
        from dokimi.novelty.shorten import render

        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(
            render(spans, best.kept_span_ids, frontmatter=frontmatter), encoding="utf-8", errors="replace"
        )
        state["saved"] = True
        print(f"OK Wrote candidate: {args.out}")
    exit_if_calls_failed(failed, Path(args.out) if args.out else None)


def cmd_novelty_view(args: argparse.Namespace) -> None:
    """Re-render the annotated view from a saved novelty artifact plus its atoms."""
    from dokimi.commands._output import write_report_text
    from dokimi.commands.novelty_atoms_file import warn_unread
    from dokimi.commands.novelty_view_inputs import colour_note, load_atom_verdicts, load_view_inputs
    from dokimi.novelty.attribute import attribute_spans
    from dokimi.novelty.report import render_annotated_html, render_annotated_markdown

    out = Path(args.out) if args.out else Path(f"annotated.{args.format}")
    check_artifact_output(str(out), replace_read_only=False, keep_parents=False)  # exit 2 before any work; the view is written in place (docs/quickstart.md "Exit codes")
    if args.atom_labels is not None and not args.atom_labels.strip():
        raise InputError("--atom-labels needs a file path")
    if args.atom_labels is not None and not args.atom_verdicts:
        raise InputError("--atom-labels needs --atom-verdicts: the labels are joined to its atoms")
    labels = None
    if args.atom_labels is not None:
        from dokimi.novelty.atom_labels import load_atom_labels

        labels = load_atom_labels(args.atom_labels)
    artifact, atoms, spans, saved = load_view_inputs(args.novelty, args.atoms)
    warn_unread(spans, "they render as `unread`, not as text that carries nothing")
    # The artifact carries aggregates only: without the atom verdicts a rebuilt view cannot
    # colour by outcome. Say so instead of implying the colours mean more than they do.
    outcomes, categories = load_atom_verdicts(args.atom_verdicts, artifact, atoms, saved)
    shares_text = None
    if labels is not None:
        from dokimi.novelty.atom_labels import format_shares, label_shares, unmatched_note

        # After load_atom_verdicts, which checked the file; an --atoms atom it has no category for
        # (or no row) is uncategorised
        rows = [{"id": atom.id, "category": (categories or {}).get(atom.id)} for atom in atoms]
        ref = artifact["artifact"]["ref"]
        note = unmatched_note(rows, ref, labels)
        if note:
            print(f"WARNING: {note}", file=sys.stderr)
        shares_text = format_shares(label_shares(rows, ref, labels))
    attributions = attribute_spans(spans, atoms, outcomes=outcomes, categories=categories)
    render = render_annotated_html if args.format == "html" else render_annotated_markdown
    title = f"{artifact['artifact']['ref']} × {artifact['model']}"
    write_report_text(out, render(attributions, title=title))
    print(f"OK Saved annotated view: {out}")
    print(colour_note(args.atom_verdicts))
    if shares_text:
        print(shares_text)


def default_dir(ref: str) -> Path:
    """Where results land when the caller named no output path."""
    return Path("results/novelty") / _safe(ref)


def _safe(ref: str) -> str:
    """A directory name from an artifact reference (`skill:a/b` -> `skill-a-b`)."""
    safe = "".join(c if c.isalnum() or c in "-_." else "-" for c in ref).strip("-.")
    return safe or "artifact"


def _print_headline(artifact: dict) -> None:
    paired = artifact["paired"]
    print(
        f"added: {paired['lenient']['added']} (lenient) / {paired['strict']['added']} (strict), "
        f"already knew: {paired['lenient']['redundant']}, "
        f"degraded: {paired['lenient']['degraded']}, "
        f"dead tokens: {artifact['spans'].get('frac_carrying_nothing')}"
    )
    _print_coverage(artifact.get("bundle") or {}, artifact.get("extraction"))
    for warning in artifact.get("warnings", []):
        print(f"WARNING {warning}", file=sys.stderr)


def _print_coverage(bundle: dict, extraction: dict | None = None) -> None:
    """How much of the artifact's readable words this run read, on stdout.

    The share is stated on stdout because the headline is what a user copies. A run under
    the floor also says so on stdout: a stderr-only warning is one a user piping the
    headline never sees, and a rate quoted off half-read skill is not a property of it.
    A capped run says the words went into the input, and how many of its atoms were probed.
    """
    from dokimi.novelty.bundle import MEASURED_SHARE_WARN_AT, Coverage
    from dokimi.novelty.report import coverage_reach, floored_percent

    went, reach = coverage_reach(extraction)
    coverage = Coverage.from_record(bundle)
    if coverage is None or not coverage.denominator("readable"):
        return
    share = coverage.measured_share
    scope = "" if coverage.include_resources else " (entry point only)"
    # The warnings below need readable words outside the entry point, so the flag always adds some.
    rerun = "" if coverage.include_resources else "; pass --include-resources to measure the bundled files"
    if share is None:
        print("coverage: unknown (a bundled file did not decode, so its words are not "
              f"counted){scope}{reach}")
        # The share is unknowable, but a floor on what was left unread is not: for an
        # entry-point run it is the stderr warning's figure, and a capped bundle run has one too.
        if coverage.counted_unmeasured_share >= 1 - MEASURED_SHARE_WARN_AT:
            part = "what this run read is" if coverage.include_resources else "the entry point is"
            print(f"WARNING: {part} half or less of the artifact's readable words, so every "
                  f"rate here describes that part, not the artifact{rerun}")
        return
    pct = floored_percent(share)
    print(f"coverage: {pct} of the artifact's readable words {went}{scope}{reach}")
    if share <= MEASURED_SHARE_WARN_AT:
        print(f"WARNING: only {pct} of the artifact's readable words {went}, so every "
              f"rate here describes that part, not the artifact{rerun}")
