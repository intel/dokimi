# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""subjects subcommand group: subject descriptors and scorecards."""

from __future__ import annotations

import argparse
from contextlib import suppress
import json
import os
import stat
import sys
from pathlib import Path

from dokimi.cli_model_ref import add_model_flag
from dokimi import cli_flags, llm_cli
from dokimi.llm import ANSWER_PROVIDERS
from dokimi.commands._output import exit_on_unwritable, write_report_text
from dokimi.eval.judge import JUDGE_PROVIDERS
from dokimi.defaults import (
    DEFAULT_ANSWER_MODEL,
    DEFAULT_ANSWER_PROVIDER,
    DEFAULT_JUDGE_PROVIDER,
    JUDGE_MODEL_FOR_PROVIDER,
    JUDGE_MODEL_HELP,
)
from dokimi.judge_rule import apply_default_judge, follow_answerer_cli, refuse_judge_model
from dokimi.files import InputError, read_json_input

# The work's task_runs artifact and its report, in --work-output-dir (else <run directory>/work).
TASK_RUNS_FILE = "task-runs.json"
TASK_RUNS_REPORT = "task-runs.md"


def cmd_subjects_list(args: argparse.Namespace) -> None:
    """List subject descriptors below a root directory."""
    # Subject descriptors live in an evaluation-content checkout, so there is no
    # in-repo default root. Name the flag instead of printing an empty list that
    # reads like "no subjects exist".
    if not args.subjects_root:
        raise InputError("no subjects root given; pass --subjects-root <checkout>/evaluation/subjects")
    root = Path(args.subjects_root)
    try:
        is_dir = root.is_dir()
    except OSError as exc:
        from dokimi.subjects.loader import name_too_long

        if not name_too_long(exc):
            raise
        is_dir = False
    if not is_dir:
        raise InputError(f"--subjects-root is not a directory: {root}")
    from dokimi.digest_entries import children_matching

    try:
        paths = sorted([*children_matching(root, "*.toml"), *children_matching(root, "*.json")])
    except OSError as exc:  # a directory that cannot be listed would read as one with no subjects
        raise InputError(f"--subjects-root cannot be listed: {root}: {exc.strerror or exc}") from exc
    for path in paths:
        try:
            from dokimi.subjects import load_subject

            descriptor = load_subject(path)
            print(f"{descriptor.id}\t{descriptor.subject.kind}\t{path}")
        except Exception as exc:  # noqa: BLE001 - one bad descriptor is listed as ERROR, the rest still print
            print(f"{path}\tERROR\t{exc}")


def cmd_subjects_show(args: argparse.Namespace) -> None:
    """Print the normalized subject plan."""
    from dokimi.subjects.loader import awareness_arm_specs, load_subject, matrix_config, work_arm_specs

    try:
        descriptor = load_subject(args.subject)
    except (ValueError, FileNotFoundError) as exc:
        raise InputError(f"cannot load subject: {exc}") from exc

    if descriptor.subject.kind == "repo":
        print(json.dumps({
            "id": descriptor.id,
            "subject": {
                "kind": "repo",
                "ref": descriptor.subject.ref,
                "manifest": descriptor.subject.manifest,
            },
            "baseline": descriptor.baseline,
        }, indent=2))
        return

    print(json.dumps({
        "id": descriptor.id,
        "subject": {
            "kind": descriptor.subject.kind,
            "ref": descriptor.subject.ref,
            "members": [member.__dict__ for member in descriptor.subject.members],
        },
        "suite": {
            "products": list(descriptor.suite.products),
            "questions": list(descriptor.suite.questions),
            "tasks": list(descriptor.suite.tasks),
        },
        "baseline": descriptor.baseline,
        "awareness_arm_specs": awareness_arm_specs(descriptor),
        "work_arm_specs": work_arm_specs(descriptor),
        "matrix": matrix_config(descriptor),
    }, indent=2))


def resolve_judge(args, descriptor) -> None:
    """Settle the judge of a ``subjects run`` once its descriptor is loaded (parse_args leaves it to this).

    The answerer is the descriptor's cells when it has explicit ones; the top-level --model is only the implicit
    cell, so its model provider does not apply then. A judge model the chosen judge provider cannot take is refused
    here, before any cell runs (parse_args checked it before the follow moved the judge).
    """
    matrix = descriptor.matrix_cells_explicit
    named = getattr(args, "judge_provider_named", False)
    if getattr(args, "judge_model", None) is JUDGE_MODEL_FOR_PROVIDER:
        try:
            apply_default_judge(args, matrix=matrix, named=named)
        except ValueError as exc:
            raise InputError(str(exc)) from exc
    follow_answerer_cli(args, matrix=matrix, named=named)
    provider, model = args.judge_provider, args.judge_model
    if provider in llm_cli.BACKENDS and model is not None and not llm_cli.accepts_model(provider, model):
        raise InputError(refuse_judge_model(provider, model, named=named,
                                            answerer_provider=None if matrix else getattr(args, "provider", None),
                                            separate_flags=True))


def cmd_subjects_run(args: argparse.Namespace) -> None:
    """Run awareness matrix cells for one subject into a run directory and write a scorecard there."""
    from dokimi.runs.rundir import open_run
    from dokimi.runs.scan import runs_root
    from dokimi.subjects import load_subject
    from dokimi.subjects.novelty_track import load_novelty_artifacts

    try:
        descriptor = load_subject(args.subject)
    except (ValueError, FileNotFoundError) as exc:
        raise InputError(f"cannot load subject: {exc}") from exc
    if descriptor.subject.kind == "repo":
        raise InputError("repo subjects are not run by `subjects run` yet; check them with `eval check --schema-only`")
    resolve_judge(args, descriptor)
    # Attached, not produced: `content novelty analyze` makes it, so a bad path fails here,
    # before any cell runs.
    try:
        novelty_artifacts, novelty_sources = load_novelty_artifacts(
            list(getattr(args, "novelty_artifact", None) or [])
        )
    except (ValueError, FileNotFoundError, json.JSONDecodeError) as exc:
        raise InputError(f"cannot load novelty artifact: {exc}") from exc
    try:
        work_tasks = _validate_subject_work_args(descriptor, args)
    except (ValueError, FileNotFoundError) as exc:
        raise InputError(f"cannot load subject work: {exc}") from exc

    baseline_arm, questions = _run_plan(descriptor, args)
    _refuse_copies_into_a_run(args)
    _refuse_work_in_another_run(args, work_tasks)
    with open_run(runs_root().path, out_dir=args.out_dir) as run:
        scorecard = _run_subject(run, descriptor, args, baseline_arm=baseline_arm, questions=questions,
                                 work_tasks=work_tasks, novelty=(novelty_artifacts, novelty_sources))
    # The copies are outside the run: a refused one exits 2, and the run stays recorded by its cells
    _save_scorecard(scorecard, Path(args.out_json) if args.out_json else None,
                    Path(args.out_md) if args.out_md else None)
    print(f"OK Run directory:           {run.path}")


def _run_subject(run, descriptor, args: argparse.Namespace, *, baseline_arm: str, questions: list[str],
                 work_tasks: list, novelty: tuple[list[dict], list[str]]) -> dict:
    """The cells of a `subjects run` in its run directory: the plan, the awareness matrix per product,
    the work, then the scorecard, saved there and returned (docs/run-directories.md)."""
    from dokimi.artifacts import load_artifact, safe_file_name
    from dokimi.commands.arms import run_config_from_args, run_matrix
    from dokimi.eval.cells import load_matrix_cells
    from dokimi.subjects import build_subject_scorecard
    from dokimi.subjects.loader import awareness_arm_specs
    from dokimi.subjects.run_plan import record_work, subject_plan

    out_dir = run.path
    matrix_path = out_dir / "matrix.cells.json"
    try:
        matrix_path.write_text(json.dumps(_matrix_config_for_run(descriptor, args), indent=2), encoding="utf-8", errors="replace")
    except OSError as exc:
        raise InputError(f"cannot write {out_dir}: {exc}") from exc
    try:
        cells = load_matrix_cells(matrix_path)
    except ValueError as exc:
        raise InputError(f"cannot load matrix run inputs: {exc}") from exc
    arms = _awareness_arm_names(awareness_arm_specs(descriptor), args)
    work = _planned_work(args, work_tasks)
    run.write_plan(subject_plan(descriptor, questions=questions, cells=cells, arms=arms, work=work,
                                judge=f"{args.judge_provider}/{args.judge_model}" if args.judge else None))

    awareness_runs: list[dict] = []
    for product, questions_path in zip(descriptor.suite.products, questions, strict=True):
        run_dir = out_dir / safe_file_name(product)
        rollup_json = run_dir / "matrix-rollup.json"
        rollup_md = run_dir / "matrix-rollup.md"
        try:
            run_matrix(
                run_config_from_args(args, product=product, baseline_arm=baseline_arm),
                arms=",".join(awareness_arm_specs(descriptor)), questions=questions_path,
                matrix_cells=str(matrix_path), out_dir=run_dir, out_json=rollup_json, out_md=rollup_md,
                plugin_deltas=not args.no_plugin_deltas,
            )
        except BaseException as exc:  # a stop in a later matrix cell keeps the cells saved before it measured
            try:  # and listed; a failure to record must not replace the error that ended the matrix
                _record_product(run, product, cells, arms, run_dir)
            except Exception as record_exc:  # noqa: BLE001 - reported below, and the error below is raised
                msg = f"recording {product} also failed: {type(record_exc).__name__}: {record_exc}"
                exc.add_note(msg)  # shown in a traceback
                with suppress(OSError, ValueError):  # stderr may be unwritable or closed
                    print(f"Error: {msg}", file=sys.stderr)  # InputError prints no traceback
            raise
        _record_product(run, product, cells, arms, run_dir)
        rollup = load_artifact("matrix_rollup", rollup_json)
        awareness_runs.append({
            "product": product,
            "questions": questions_path,
            "matrix_rollup": str(rollup_json),
            "rollup": rollup,
        })

    work_model = work.model if work is not None else None

    def on_row(row: dict) -> None:  # each work cell once it ends, so a stop keeps the verdicts before it
        record_work(run, row, work_model, dry_run=args.work_dry_run)

    work_run = _run_subject_work(descriptor, args, out_dir=out_dir, tasks=work_tasks, on_row=on_row)
    if work_run and work_run.get("status") == "run":
        task_runs = Path(work_run["task_runs"])
        found, home = task_runs.resolve(), out_dir.resolve()  # resolved: a '..' may still land inside
        if found.is_relative_to(home):  # --work-output-dir may put the work elsewhere
            run.add_artifact("task_runs", out_dir / found.relative_to(home))
    scorecard = build_subject_scorecard(
        descriptor,
        awareness_runs=awareness_runs,
        work_run=work_run,
        out_dir=out_dir,
        novelty_artifacts=novelty[0],
        novelty_sources=novelty[1],
    )
    in_run = run.artifact_path("subject_scorecard")
    _save_scorecard(scorecard, in_run, in_run.with_suffix(".md"))
    return scorecard


def _record_product(run, product: str, cells: list, arms: list[str], product_dir: Path) -> None:
    """Give one product's awareness cells the status of the `arms.v1` files its matrix saved, and list
    those, a stopped cell's partial file, the rollup and the plugin deltas in run.json."""
    from dokimi.artifacts import safe_file_name
    from dokimi.subjects.run_plan import record_awareness

    saved = {cell.name: product_dir / "cells" / f"{safe_file_name(cell.name)}.json" for cell in cells}
    record_awareness(run, product, cells, arms, {name: path for name, path in saved.items() if _is_saved(path)})
    run.add_artifact("matrix_rollup", product_dir / "matrix-rollup.json")
    for path in sorted((product_dir / "cells").glob("*.json")):  # finished cells and a stopped one's partial file
        run.add_artifact("arms", path)
    for path in sorted(product_dir.glob("plugin-delta-*.json")):
        run.add_artifact("plugin_delta", path)


def _is_saved(path: Path) -> bool:
    """Whether a matrix cell saved ``path``, and can be read. A file the user cannot stat or read, or one that
    is not UTF-8 JSON, is a refusal naming it, not a traceback; reading it here keeps that refusal ahead of any
    run.json write for the product."""
    try:
        mode = path.stat().st_mode  # Path.is_file() suppresses permission errors on Python 3.14.
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:  # e.g. a parent directory the user cannot search
        reason = getattr(exc, "strerror", None) or exc
        raise InputError(f"cannot read {path}: {reason}") from exc
    if not stat.S_ISREG(mode):
        return False
    read_json_input(path)  # a file mode 000 is stat-able but not readable; a truncated one is not JSON
    return True


def _refuse_copies_into_a_run(args: argparse.Namespace) -> None:
    """--out and --out-md are copies outside every run directory: in this run's (--out-dir, else
    ``<runs root>/<run_id>``) or one holding a ``run.json`` they could replace its run.json, plan or result."""
    from dokimi.runs.rundir import in_a_run

    out_json = Path(args.out_json) if args.out_json else None
    out_md = Path(args.out_md) if args.out_md else (out_json.with_suffix(".md") if out_json else None)
    home = _run_home(args)
    for copy in (path for path in (out_json, out_md) if path is not None):
        try:
            inside = in_a_run(copy, home)
        # A symlink loop raises RuntimeError before Python 3.13.
        except (OSError, RuntimeError) as exc:
            raise InputError(f"cannot resolve {copy}: {exc}") from exc
        if inside:
            raise InputError(f"{copy} is in a run directory; the run keeps its scorecard there itself: "
                             "give --out / --out-md a file outside every run directory")


def _run_home(args: argparse.Namespace) -> Path:
    """The directory `open_run` gives this run: --out-dir, else ``<runs root>/<run_id>``."""
    from dokimi.artifacts import run_id
    from dokimi.runs.scan import runs_root

    return Path(args.out_dir) if args.out_dir is not None else runs_root().path / run_id()


def _refuse_work_in_another_run(args: argparse.Namespace, tasks: list) -> None:
    """A --work-output-dir in (or under) a directory holding a ``run.json`` would replace that run's listed task_runs;
    so would a path the work writes there (task-runs.json, a cell directory) that is a symlink into one. In this
    run's directory, a work path at one of the run's own names (result.v1.json, ...) would take that file's place."""
    from dokimi.runs.rundir import RUN_FILE

    if not args.work_output_dir:
        return
    work_dir = Path(args.work_output_dir)
    try:
        # resolved: a '..' or a symlink may lead into one
        reals = [path.resolve() for path in _work_paths(work_dir, tasks, args)]
        inside = any((parent / RUN_FILE).exists() for real in reals for parent in (real, *real.parents))
        home = _run_home(args).resolve()
    # A symlink loop raises RuntimeError before Python 3.13.
    except (OSError, RuntimeError) as exc:
        raise InputError(f"cannot resolve --work-output-dir {work_dir}: {exc}") from exc
    own = _run_own_names() - {"work"}  # <run directory>/work is the work's default place
    taken = sorted({part for real in reals if real != home and real.is_relative_to(home)
                    if (part := real.relative_to(home).parts[0]).casefold() in own})
    if taken:
        raise InputError(f"--work-output-dir {work_dir} would write over this run's {', '.join(taken)}; leave it out "
                         "(the work goes to <run directory>/work) or give another directory")
    if inside:
        raise InputError(f"--work-output-dir {work_dir} is in another run's directory; leave it out (the work goes "
                         "to <run directory>/work) or give a directory outside every run directory")


def _work_paths(work_dir: Path, tasks: list, args: argparse.Namespace) -> list[Path]:
    """The paths the work writes under ``work_dir``: its task_runs files, each cell's directory with the
    directories leading to it, and the symlinks a harness would write through in an earlier cell's directory
    (not what a cell finds inside its agent workspace)."""
    from dokimi.harnesses.runner import cell_output_dir

    paths = [work_dir, work_dir / TASK_RUNS_FILE, work_dir / TASK_RUNS_REPORT]
    for task in tasks:
        for harness in _work_harnesses(args):
            for rep in range(1, max(1, args.work_repeats) + 1):
                cell = cell_output_dir(work_dir, task.name, harness, rep)
                paths += [cell.parent.parent, cell.parent, cell, *_links_in_cell(cell)]
    return paths


def _links_in_cell(cell: Path) -> list[Path]:
    """The symlinks in an earlier cell's directory outside its agent workspace ``work/``: a harness opens its
    files there (run.log, prompt.txt, ...) through them. ``work/`` is the agent's, removed before a cell reuses it.
    A symlinked cell is walked where it leads: the harness writes its files there."""
    def unlisted(exc: OSError) -> None:  # an unlisted directory may hold a link: the caller refuses it
        raise exc

    if not cell.is_dir():
        return []
    links = []
    for root, dirs, files in os.walk(cell, onerror=unlisted):  # does not follow a symlinked directory: lists it in dirs
        here = Path(root)
        if here == cell and "work" in dirs:
            dirs.remove("work")
        links += [here / name for name in (*dirs, *files) if (here / name).is_symlink()]
        if shared := [here / name for name in files if (here / name).lstat().st_nlink > 1]:
            raise InputError(f"{shared[0]} is a hard link, so a harness writing it would change its other names "
                             "too; remove it or give another --work-output-dir")
    return links


def _save_scorecard(scorecard: dict, out_json: Path | None, out_md: Path | None) -> None:
    """The scorecard at ``out_json`` and its report at ``out_md`` (``out_json`` with ``.md`` when not given)."""
    from dokimi.artifacts import save_artifact
    from dokimi.report.subject_report import render_subject_scorecard

    if out_json is not None:
        with exit_on_unwritable(out_json):
            save_artifact("subject_scorecard", scorecard, out_json)
        print(f"OK Saved subject scorecard: {out_json}")
    out_md = out_md or (out_json.with_suffix(".md") if out_json else None)
    if out_md is not None:
        with exit_on_unwritable(out_md):
            out_md.parent.mkdir(parents=True, exist_ok=True)
            write_report_text(out_md, render_subject_scorecard(scorecard))
        print(f"OK Saved subject report:    {out_md}")


def cmd_subjects_evidence(args: argparse.Namespace) -> None:
    """Render a saved subject scorecard as a skill_evidence.v1 document; no model calls."""
    from dokimi.artifacts import ArtifactValidationError, load_artifact, save_artifact
    from dokimi.subjects.evidence import build_skill_evidence

    try:
        scorecard = load_artifact("subject_scorecard", Path(args.scorecard))
    except (OSError, ValueError, ArtifactValidationError) as exc:
        raise InputError(f"cannot read subject scorecard {args.scorecard}: {exc}") from exc
    try:
        evidence = build_skill_evidence(scorecard, source=str(args.scorecard))
    except (AttributeError, TypeError) as exc:
        raise InputError(f"{args.scorecard} is not a well-formed subject scorecard: {exc}") from exc
    if not evidence["results"]:
        raise InputError(f"{args.scorecard} holds no awareness arm with a baseline to compare against: "
                         "nothing to publish")
    out = Path(args.out) if args.out else Path(args.scorecard).with_name("skill-evidence.json")
    try:
        out_real = out.resolve()
        # save_artifact keeps and removes "<out>.rejected"; that sibling must not be the scorecard.
        stale_real = out.with_name(out.name + ".rejected").resolve()
        card_real = Path(args.scorecard).resolve()
    # A symlink loop raises RuntimeError before Python 3.13; "." or "/" has no name, so with_name raises ValueError.
    except (OSError, RuntimeError, ValueError) as exc:
        raise InputError(f"cannot resolve --out {out}: {exc}") from exc
    if out_real == card_real:
        raise InputError("--out names the scorecard itself; pick another file")
    if stale_real == card_real:
        raise InputError(f"{out}.rejected is the scorecard; a save to {out} would delete or overwrite it; pick another --out")
    try:
        with exit_on_unwritable(out):
            save_artifact("skill_evidence", evidence, out)
    except ArtifactValidationError as exc:
        raise InputError(f"{args.scorecard} holds a value the evidence schema rejects: {exc}") from exc
    for warning in evidence["warnings"]:
        print(f"WARN {warning}", file=sys.stderr)
    print(f"OK Saved skill evidence: {out} ({len(evidence['results'])} results)")


def add_list_show_subject(catalog_list_p) -> None:
    """The subject-kind argument of `catalog list --kind subject` (#94 M3: `subjects list`)."""
    catalog_list_p.add_argument(
        "--subjects-root",
        default=None,
        dest="subjects_root",
        help=(
            "Directory holding subject descriptors (*.toml/*.json). Required with --kind subject; the "
            "descriptors live in a separate evaluation-content checkout, e.g. "
            "--subjects-root /path/to/content-repo/evaluation/subjects"
        ),
    )


def register(sub, positive_int) -> None:
    """Add the `subjects` subcommand group: run and evidence (`list|show` are `catalog`, #94 M3)."""
    subjects_p = sub.add_parser(
        "subjects",
        help="Run evaluation subjects (artifact + suite) into scorecards",
    )
    subjects_sub = subjects_p.add_subparsers(dest="subjects_cmd", required=True)

    run_p = subjects_sub.add_parser("run", help="Run subject awareness matrix and write scorecard")
    run_p.add_argument("subject", help="Subject descriptor path (.toml or .json)")
    run_p.add_argument("--out-dir", default=None, dest="out_dir",
                       help="Directory for the matrix cells and the subject scorecard")
    cli_flags.add(run_p, "output", "--out", default=None, dest="out_json",
                  help="Subject scorecard JSON path (default: subject-scorecard.json in --out-dir)")
    run_p.add_argument("--out-md", default=None, dest="out_md",
                       help="Subject scorecard Markdown path (default: --out with .md)")
    add_model_flag(
        run_p, "--model", dest="model", provider_dest="provider",
        providers=ANSWER_PROVIDERS, default_model=DEFAULT_ANSWER_MODEL, default_provider=DEFAULT_ANSWER_PROVIDER,
        help=argparse.SUPPRESS,
    )
    run_p.add_argument("--harness", default="arms-runner", help=argparse.SUPPRESS)
    run_p.add_argument("--context7-id", default=None, dest="context7_id",
                       help="Explicit Context7 library ID for doc arms (skips resolution)")
    run_p.add_argument("--judge", action="store_true",
                       help="Also score each arm with the LLM-as-judge")
    run_p.add_argument("--judge-model", default=JUDGE_MODEL_FOR_PROVIDER, dest="judge_model",
                       help=JUDGE_MODEL_HELP)
    run_p.add_argument("--judge-provider", default=DEFAULT_JUDGE_PROVIDER, dest="judge_provider",
                       choices=JUDGE_PROVIDERS, help="Provider the judge model runs on (see --judge-model)")
    run_p.add_argument("--top-k", type=positive_int, default=5, dest="top_k",
                       help="Docs to retrieve before reranking, for doc/MCP arms (default: 5)")
    run_p.add_argument("--rerank-threshold", type=float, default=0.3, dest="rerank_threshold",
                       help="Min relevance score for a doc to be kept after reranking")
    run_p.add_argument("--max-iterations", type=positive_int, default=6, dest="max_iterations",
                       help="Max tool-call rounds for agentic arms (default: 6)")
    cli_flags.add(run_p, "tokens", "--max-output-tokens", metavar="N", type=positive_int, default=None, dest="max_tokens",
                  help="Output-token ceiling per answer. Raise for reasoning models, which "
                  "can spend the provider default entirely on reasoning and return empty text")
    run_p.add_argument("--grounded-from-topics", action="store_true", dest="grounded_from_topics",
                       help="Let the judge use a question's expected_topics as ground truth when they "
                            "are substantive answer statements, enabling the factual_grounding "
                            "dimension for curated golden sets. Keyword-style topics are ignored")
    run_p.add_argument("--concurrency", type=positive_int, default=5,
                       help="Answers in flight at once")
    run_p.add_argument("--no-plugin-deltas", action="store_true", dest="no_plugin_deltas",
                       help="Do not compute the paired plugin_delta artifacts")
    run_p.add_argument(
        "--novelty-artifact", action="append", default=None, dest="novelty_artifact",
        metavar="PATH",
        help="Attach a novelty.v1 artifact from `content novelty analyze` (repeatable, one per "
             "(artifact, model) pair). Reported per cell and never averaged: novelty is a property "
             "of a pair, and ranking artifacts by `added` inside one model correlated with the "
             "measured task delta at -0.446. All novelty checks are soft and never block",
    )
    run_p.add_argument(
        "--work-harnesses",
        default="",
        dest="work_harnesses",
        help=(
            "Comma-separated executable-task harnesses for suite.tasks "
            "(for example: codex,docker-claude-skill:/path/to/skills-repo/skills/<name>)."
        ),
    )
    run_p.add_argument(
        "--tasks-root",
        default=None,
        dest="tasks_root",
        help=(
            "Directory holding the task directories named in suite.tasks, e.g. "
            "<checkout>/evaluation/harbor/tasks. Without it, a suite.tasks entry has "
            "to be a full path to a task directory."
        ),
    )
    run_p.add_argument("--work-baseline-harness", default=None, dest="work_baseline_harness",
                       help="Baseline harness for task-suite deltas (added first if absent from --work-harnesses)")
    run_p.add_argument("--work-model", default=None, dest="work_model",
                       help="Model for the task-suite work harnesses (default: --model)")
    run_p.add_argument("--work-output-dir", default=None, dest="work_output_dir",
                       help="Directory for the task-suite runs (default: <out-dir>/work)")
    run_p.add_argument("--work-command-template", default=None, dest="work_command_template",
                       help="Shell command template that runs one cell of a command harness")
    cli_flags.add(run_p, "reps", "--reps", type=positive_int, default=1, dest="work_repeats", metavar="N",
                  help="Repetitions of each (task, harness) cell of suite.tasks (default 1); "
                       "the arms matrix runs once")
    run_p.add_argument(
        "--work-dry-run",
        action="store_true",
        dest="work_dry_run",
        help="Build the task_runs artifact without invoking executable-task agents.",
    )
    run_p.add_argument(
        "--skip-work",
        action="store_true",
        dest="skip_work",
        help="Skip suite.tasks even when the subject descriptor declares them.",
    )
    run_p.set_defaults(func=cmd_subjects_run, defer_judge_default=True)

    evidence_p = subjects_sub.add_parser(
        "evidence",
        help="Render a subject scorecard as a skill_evidence.v1 document (no model calls)",
    )
    evidence_p.add_argument("scorecard", help="subject_scorecard JSON written by `subjects run`")
    evidence_p.add_argument("--out", default=None,
                            help="Output file (default: skill-evidence.json next to the scorecard)")
    evidence_p.set_defaults(func=cmd_subjects_evidence)


def _run_plan(descriptor, args: argparse.Namespace) -> tuple[str, list[str]]:
    """The baseline arm name and per-product questions, or exit 2 when the descriptor cannot run.

    Checked before anything is written, so a descriptor that cannot run leaves no run directory behind."""
    from dokimi.subjects.loader import awareness_arm_specs

    try:
        baseline_arm = _baseline_arm_name(descriptor.baseline, args)
        _validate_unique_awareness_arm_names(awareness_arm_specs(descriptor), args)
        questions = _questions_for_products(descriptor.suite.products, descriptor.suite.questions)
        _validate_unique_product_output_dirs(descriptor.suite.products)
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    return baseline_arm, questions


def _questions_for_products(products: tuple[str, ...], questions: tuple[str, ...]) -> list[str]:
    if len(questions) == len(products):
        return list(questions)
    if len(questions) == 1:
        return [questions[0] for _ in products]
    raise ValueError(
        "suite.questions must contain either one shared file or one file per suite.product"
    )


def _run_own_names() -> set[str]:
    """What `_run_subject` keeps in the run directory next to the product directories, case-folded: on a
    case-insensitive filesystem (Windows, macOS) ``RESULT.v1.json`` is ``result.v1.json``."""
    from dokimi.artifacts import SCHEMA_VERSIONS
    from dokimi.runs.rundir import RUN_FILE

    scorecard = SCHEMA_VERSIONS["subject_scorecard"]
    names = {RUN_FILE, f"{SCHEMA_VERSIONS['plan']}.json", f"{SCHEMA_VERSIONS['result']}.json",
             "matrix.cells.json", f"{scorecard}.json", f"{scorecard}.md", "work"}
    return {name.casefold() for name in names}


def _validate_unique_product_output_dirs(products: tuple[str, ...]) -> None:
    from dokimi.artifacts import safe_file_name

    safe_names = [safe_file_name(product) for product in products]
    dot_names = [product for product, safe in zip(products, safe_names, strict=True) if safe in {".", ".."}]
    if dot_names:
        raise ValueError(
            "suite.products must not resolve to '.' or '..' output directories: "
            + ", ".join(dot_names)
        )
    taken = [product for product, safe in zip(products, safe_names, strict=True) if safe.casefold() in _run_own_names()]
    if taken:
        raise ValueError(
            "suite.products must not resolve to a name the run directory keeps for itself: "
            + ", ".join(taken)
        )
    collisions = sorted({name for name in safe_names if safe_names.count(name) > 1})
    if collisions:
        details = ", ".join(
            f"{name}: {', '.join(product for product in products if safe_file_name(product) == name)}"
            for name in collisions
        )
        raise ValueError(f"suite.products collide after output directory sanitization: {details}")


def _validate_unique_awareness_arm_names(arm_specs: list[str], args: argparse.Namespace) -> None:
    from dokimi.treatments import create_treatments

    try:
        create_treatments(
            arm_specs,
            top_k=args.top_k,
            rerank_threshold=args.rerank_threshold,
        )
    except ValueError as exc:
        if "Duplicate arm name" not in str(exc):
            raise
        raise ValueError(
            "subject awareness arms resolve to duplicate runtime names; "
            "use a baseline with a distinct treatment kind or split this comparison"
        ) from exc


def _matrix_config_for_run(descriptor, args: argparse.Namespace) -> dict:
    """Build matrix config, honoring CLI model/provider when descriptor omitted cells."""
    from dokimi.subjects.loader import matrix_config

    if descriptor.matrix_cells_explicit:
        return matrix_config(descriptor)
    return {
        "matrix": {
            "cells": [{
                "id": "arms-runner",
                "model": args.model,
                "provider": args.provider,
                "harness": args.harness,
                "plugins": [],
            }]
        }
    }


def _baseline_arm_name(baseline_spec: str, args: argparse.Namespace) -> str:
    """Resolve a baseline treatment spec to its runtime arm name."""
    from dokimi.treatments import create_treatments

    treatment = create_treatments(
        [baseline_spec],
        top_k=args.top_k,
        rerank_threshold=args.rerank_threshold,
    )[0]
    return treatment.name


def _awareness_arm_names(arm_specs: list[str], args: argparse.Namespace) -> list[str]:
    """The runtime names of the awareness arms, as the arms runner names them."""
    from dokimi.treatments import create_treatments

    return [t.name for t in create_treatments(arm_specs, top_k=args.top_k, rerank_threshold=args.rerank_threshold)]


def _named_work_harnesses(args: argparse.Namespace) -> list[str]:
    """--work-harnesses, each once: a repeated one would plan its cells twice (plan.v1 cell ids are unique)."""
    return list(dict.fromkeys(h.strip() for h in args.work_harnesses.split(",") if h.strip()))


def _work_harnesses(args: argparse.Namespace) -> list[str]:
    """--work-harnesses, with --work-baseline-harness first when it is not among them."""
    harnesses = _named_work_harnesses(args)
    if args.work_baseline_harness and args.work_baseline_harness not in harnesses:
        harnesses.insert(0, args.work_baseline_harness)
    return harnesses


def _planned_work(args: argparse.Namespace, tasks: list):
    """The work a run plans: none without suite.tasks or with --skip-work (no task is loaded then)."""
    from dokimi.subjects.run_plan import Work

    if not tasks:
        return None
    return Work(harnesses=_work_harnesses(args), model=args.work_model or args.model,
                tasks={task.name: task.path for task in tasks}, repeats=args.work_repeats)


def _run_subject_work(descriptor, args: argparse.Namespace, *, out_dir: Path, tasks: list | None = None,
                      on_row=lambda row: None) -> dict | None:
    """Run executable task suites for a subject when explicitly requested; ``on_row`` gets each
    ``task_runs.v1`` row once its cell ends."""
    if not descriptor.suite.tasks:
        return None
    if args.skip_work:
        return {
            "status": "skipped",
            "tasks": list(descriptor.suite.tasks),
            "arm_specs": _work_arm_specs(descriptor),
            "warnings": ["suite.tasks skipped by --skip-work"],
        }

    harnesses = _work_harnesses(args)
    tasks = tasks if tasks is not None else _validate_subject_work_args(descriptor, args)

    from dokimi.artifacts import save_artifact
    from dokimi.harnesses import PreflightError, TaskSuiteRunner
    from dokimi.report.task_runs_report import render_task_runs_report

    work_dir = Path(args.work_output_dir) if args.work_output_dir else out_dir / "work"
    task_runs_path = work_dir / TASK_RUNS_FILE
    runner = TaskSuiteRunner(
        tasks=tasks,
        harnesses=harnesses,
        model=args.work_model or args.model,
        baseline_harness=args.work_baseline_harness,
        output_root=work_dir,
        command_template=args.work_command_template,
        dry_run=args.work_dry_run,
        repeats=args.work_repeats,
        on_row=on_row,
    )
    try:
        runner.validate_harnesses()
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    try:
        artifact = runner.run()
    except PreflightError as exc:
        raise SystemExit(f"Error: {exc}") from None
    task_runs_md = work_dir / TASK_RUNS_REPORT
    with exit_on_unwritable(task_runs_path):
        save_artifact("task_runs", artifact, task_runs_path)
    with exit_on_unwritable(task_runs_md):
        task_runs_md.parent.mkdir(parents=True, exist_ok=True)
        write_report_text(task_runs_md, render_task_runs_report(artifact))
    return {
        "status": "run",
        "tasks": list(descriptor.suite.tasks),
        "arm_specs": _work_arm_specs(descriptor),
        "harnesses": harnesses,
        "task_runs": str(task_runs_path),
        "task_report": str(task_runs_md),
        "summary": artifact.get("summary", {}),
    }


def _work_arm_specs(descriptor) -> list[str]:
    from dokimi.subjects.loader import work_arm_specs

    return work_arm_specs(descriptor)


def _validate_subject_work_args(descriptor, args: argparse.Namespace) -> list:
    if not descriptor.suite.tasks or args.skip_work:
        return []
    if not _named_work_harnesses(args):
        raise ValueError(
            "suite.tasks declared; pass --work-harnesses <harness[,harness]> "
            "to run them, or --skip-work to leave work.status=skipped"
        )
    from dokimi.harnesses import load_task

    root = getattr(args, "tasks_root", None)
    tasks = [load_task(task, root=Path(root) if root else None) for task in descriptor.suite.tasks]
    names = [task.name for task in tasks]
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:  # their cells would share ids in plan.v1, and their outputs one directory
        raise ValueError(f"suite.tasks names more than one task {', '.join(repeated)}; give each task a distinct name")
    return tasks
