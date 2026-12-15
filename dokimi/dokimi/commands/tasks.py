# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""tasks subcommand group: run executable coding tasks through harnesses."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dokimi import cli_flags
from dokimi.commands.explore import list_localization_tasks
from dokimi.exit_codes import EXIT_FAILURE
from dokimi.files import InputError

_TASKS_ROOT_HELP = (
    "Directory holding one sub-directory per task (each with task.toml or task.md). "
    "Required for bare task names and for --all; the tasks live in a separate "
    "evaluation-content checkout, e.g. "
    "--tasks-root /path/to/content-repo/evaluation/harbor/tasks"
)


def _tasks_root(args: argparse.Namespace) -> Path | None:
    """Resolve --tasks-root, refusing a path that is not a directory.

    Task discovery itself tolerates an absent directory, because a content
    checkout may legitimately ship no executable tasks. A root the user named
    explicitly is different: a typo there would otherwise look like a suite
    with zero tasks.
    """

    if not args.tasks_root:
        return None
    root = Path(args.tasks_root)
    if not root.is_dir():
        raise InputError(f"--tasks-root is not a directory: {root}")
    return root


def cmd_tasks_list(args: argparse.Namespace) -> None:
    if args.format == "localization":  # `explore list` before #94 M1: the exploration task YAMLs
        return list_localization_tasks(args)
    if args.repo_root is not None:  # only the localization tasks read a repo; a terminal-bench task has none
        raise InputError("--repo-root is for --format localization")
    from dokimi.harnesses import discover_tasks

    root = _tasks_root(args)
    try:
        tasks = discover_tasks(root)
    except (ValueError, OSError) as exc:  # no root given, or a root (or a task file) that cannot be read
        raise InputError(str(exc)) from exc
    for task in tasks:
        tags = task.metadata.get("tags") or []
        difficulty = task.metadata.get("difficulty", "?")
        print(f"{task.name}\t{difficulty}\t{','.join(tags)}")


def _inspect_line(report: dict) -> str:
    n = report["items"]
    items = "" if n is None else f"\t{n} item{'' if n == 1 else 's'}"
    return f"{report['path']}\t{report['format']}\t{report['kind']}{items}\t-> {', '.join(report['consumers'])}"


def _print_inspect(reports: list[dict]) -> None:
    for r in reports:
        print(_inspect_line(r))
        if r["present"] or r["missing"]:
            print(f"  parts: {', '.join(r['present']) or '-'}; missing: {', '.join(r['missing']) or '-'}")
        for alt in r["alternatives"]:
            print(f"  ambiguous: also {alt['format']} ({alt['confidence']:.2f}: {', '.join(alt['evidence'])})")
        for problem in r["problems"]:
            print(f"  problem: {problem}")
    by_format: dict[str, int] = {}
    for r in reports:
        by_format[r["format"]] = by_format.get(r["format"], 0) + 1
    print(f"{len(reports)} item{'' if len(reports) == 1 else 's'}: " + ", ".join(f"{f} {n}" for f, n in sorted(by_format.items())))


def cmd_tasks_inspect(args: argparse.Namespace) -> None:
    """Detect the eval-task format of a path (or of everything under it) and report its structure."""
    from dokimi.artifacts import save_artifact, stamp
    from dokimi.task_formats import inspect_path

    try:
        reports = [r.as_dict() for r in inspect_path(Path(args.path))]
    except FileNotFoundError as exc:
        raise InputError(str(exc)) from exc
    payload = {"root": str(args.path), "items": reports}
    if args.out:
        try:
            save_artifact("task_inspect", payload, Path(args.out))
        except OSError as exc:
            raise InputError(f"cannot write {args.out}: {exc}") from exc
    if args.json:
        from dokimi import cli_output

        # a value JSON cannot hold prints as its str(), as this leaf always did; emit itself is strict
        data = json.loads(json.dumps(stamp("task_inspect", dict(payload)), default=str))
        cli_output.emit_leaf("eval inspect", data)
    else:
        _print_inspect(reports)


def cmd_tasks_harnesses(args: argparse.Namespace) -> None:
    from dokimi.harnesses import known_harnesses

    for name, description in known_harnesses().items():
        print(f"{name}\t{description}")


def _launch_mismatches(harnesses: list[str], baseline: str | None) -> list[str]:
    """Claude arms whose agent runs somewhere else than the baseline's (host vs container).

    Their pass rates come from different sandboxes, so a delta between them is
    not the treatment's alone.
    """
    from dokimi.harnesses import create_harness
    from dokimi.harnesses.docker_solver import DockerSolverHarness

    def location(name: str) -> str | None:
        try:
            h = create_harness(name)
        except ValueError:
            return None
        return h.agent_location if isinstance(h, DockerSolverHarness) and h.mode == "claude" else None

    base = location(baseline) if baseline else None
    if base is None:
        return []
    where = {"host": "on the host", "container": "in the task container"}
    return [f"{h} runs its agent {where[loc]}, the baseline {baseline} {where[base]}"
            for h in harnesses if h != baseline and (loc := location(h)) not in (None, base)]


def _select_swebench(args: argparse.Namespace) -> list:
    """Stage the selected rows of a SWE-bench dataset file under the output dir."""
    built = _swebench_rows(args)
    _stage(built)
    return [task for task, _ in built]


def _swebench_rows(args: argparse.Namespace) -> list:
    """The selected rows of a SWE-bench dataset file, each a task and its files, checked and not written yet."""
    from dokimi.harnesses.swebench import KNOWN_BAD, build_swebench, read_instances

    ids = None if args.all else [t.strip() for t in (args.tasks or "").split(",") if t.strip()]
    if ids == []:
        raise InputError("No tasks selected. Pass --tasks <instance_id[,...]> or --all.")
    _refuse_repeats("task", ids or [])
    try:
        if ids is None:
            skipped = sorted(KNOWN_BAD.keys() & {str(r.get("instance_id")) for r in read_instances(Path(args.swe_bench))})
            if skipped:
                print(f"--swe-bench --all skips {len(skipped)} known-bad rows (name them in --tasks to run them): "
                      + ", ".join(skipped), file=sys.stderr)
        built = build_swebench(Path(args.swe_bench), _output_dir(args) / SWE_BENCH_DIR, ids)
    except (OSError, ValueError) as exc:  # SweBenchError and bad JSON are ValueErrors
        raise InputError(f"--swe-bench: {exc}") from exc
    if not built:  # an empty run must not exit 0 with an empty artifact
        raise InputError(f"--swe-bench: no runnable rows in {args.swe_bench} "
                         "(--all skips the known-bad rows)")
    return built


def _stage(built: list) -> None:
    from dokimi.harnesses.swebench import write_staged

    try:
        write_staged(built)
    except OSError as exc:
        raise InputError(f"--swe-bench: {exc}") from exc


def _refuse_repeats(kind: str, names: list[str]) -> None:
    repeated = sorted({n for n in names if names.count(n) > 1})
    if repeated:
        raise InputError(f"Repeated {kind}: {', '.join(repeated)}. List each once; use --reps to run it again.")


def _select_tasks(args: argparse.Namespace) -> list:
    from dokimi.harnesses import discover_tasks, load_task

    if getattr(args, "swe_bench", None):
        return _select_swebench(args)
    root = _tasks_root(args)
    try:
        if args.all:
            tasks = discover_tasks(root)
        else:
            task_names = [t.strip() for t in args.tasks.split(",") if t.strip()]
            _refuse_repeats("task", task_names)
            tasks = [load_task(t, root=root) for t in task_names]
            # cells and output dirs are keyed by the loaded name, not the spelling
            _refuse_repeats("task", [t.name for t in tasks])
    except (ValueError, OSError, RecursionError) as exc:  # a missing or unreadable task, deeply nested YAML
        raise InputError(str(exc)) from exc
    if not tasks:
        raise InputError("No tasks selected. Pass --tasks <name[,name]> or --all.")
    return tasks


def _print_summary(output: dict) -> None:
    for row in output["results"]:
        if row.get("metrics", {}).get("setup_error_code"):
            print(f"{row['task']} / {row['harness']}: {row['metrics']['error']} "
                  f"({len(output.get('unattempted', []))} unattempted cells)", file=sys.stderr)
    for harness, stats in output["summary"]["per_harness"].items():
        rate = stats["pass_rate"]
        rate_s = "n/a" if rate is None else f"{rate:.2%}"
        cost = stats.get("cost", {}).get("total_cost_usd")
        cost_s = "" if cost is None else f", cost=${cost:.4f}"
        scored = stats.get("scored", stats["n"])
        errored_s = f", {stats['errored']} errored" if stats.get("errored") else ""
        print(
            f"{harness}: {stats['passed']}/{scored} pass ({rate_s}){errored_s}, "
            f"ops={stats['operation_count']}, elapsed={stats['elapsed_sec']:.2f}s{cost_s}"
        )
    for harness, cmp_row in output["summary"]["comparisons"].items():
        delta = cmp_row["pass_rate_delta"]
        delta_s = "n/a" if delta is None else f"{delta:+.2%}"
        cost_delta = cmp_row.get("cost_delta_usd")
        cost_s = "" if cost_delta is None else f", cost delta ${cost_delta:+.4f}"
        print(f"{harness} vs {cmp_row['baseline_harness']}: pass-rate delta {delta_s}{cost_s}")


def _cell_state(row: dict, dry_run: bool) -> str:
    from dokimi.measure import as_float
    from dokimi.harnesses.runner import is_errored

    if is_errored(row):
        return "errored"
    if dry_run and row.get("metrics", {}).get("dry_run"):
        return "planned"
    return "unscored" if as_float(row.get("reward")) is None else "scored"


def _check_completion(output: dict, *, dry_run: bool = False) -> None:
    """A completed failing grade is evidence; an errored or absent cell is not."""
    from collections import Counter

    planned = {(task["name"], harness, rep)
               for task in output["tasks"] for harness in output["harnesses"]
               for rep in range(1, output.get("repeats", 1) + 1)}
    seen = {(r["task"], r["harness"], r.get("repeat", 1)) for r in output["results"]}
    counts = Counter(_cell_state(row, dry_run) for row in output["results"])
    missing = planned - seen
    duplicate = len(output["results"]) - len(seen)
    unplanned = seen - planned
    if dry_run:
        print(f"Plan: {counts['planned']} supported cells; not executed")
    incomplete = counts["errored"] + counts["unscored"] + len(missing) + duplicate + len(unplanned)
    if incomplete or not planned:
        print(f"✗ incomplete: {counts['scored']} scored, {counts['errored']} errored, "
              f"{counts['unscored']} unscored, {len(missing)} missing of {len(planned)} planned cells",
              file=sys.stderr)
        if duplicate or unplanned:
            print(f"  invalid identities: {duplicate} duplicate, {len(unplanned)} unplanned", file=sys.stderr)
        for task, harness, rep in sorted(missing):
            print(f"  missing: {task} / {harness} / repeat {rep}", file=sys.stderr)
        sys.exit(EXIT_FAILURE)


def _print_null_check(output: dict) -> bool:
    """Print each task's oracle and null cells; True when every task passes both (#808, G6)."""
    from dokimi.harnesses import null_check

    verdicts = null_check.task_verdicts(output["results"])
    print("Null check (the oracle passes; the untouched start fails its tests):")
    for task, (oracle, null) in verdicts.items():
        print(f"  {task}  oracle={oracle}  null={null}")
    ok = null_check.all_pass(verdicts)
    if not ok:
        failed = sum(1 for o, n in verdicts.values() if not (o == "pass" and n == null_check.NULL_FAIL))
        print(f"Null check failed: {failed} of {len(verdicts)} task(s) not ok" if verdicts
              else "Null check failed: no task ran", file=sys.stderr)
    return ok


TASKS_RUN_KIND = "tasks run"  # the cli_output.v1 kind of this leaf
DEFAULT_OUT_DIR = "results/task-runs"  # without --out-dir: no run directory, the output where it always was
TASK_RUNS_FILE = "task_runs.json"
SWE_BENCH_DIR = "swe-bench-tasks"


def _output_dir(args: argparse.Namespace) -> Path:
    return Path(args.output_dir or DEFAULT_OUT_DIR)


def cmd_tasks_run(args: argparse.Namespace) -> None:
    from dokimi import cli_output

    result: dict = {}  # what the run produced, kept so a --json document can say what happened when it stops early
    if not args.json:
        _run_tasks(args, result)
        return
    try:
        with cli_output.quiet_stdout():  # stdout holds only the one document; the run's own lines go to stderr
            _run_tasks(args, result)
    except InputError as exc:
        if "output" in result:
            _emit_tasks_document(args, result, complete=False, input_error=str(exc))
        raise
    except SystemExit as exc:  # the completion check or the null check exits 1 once the run's output is known
        if "output" in result:
            _emit_tasks_document(args, result, complete=False)
        elif isinstance(exc.code, str):  # a preflight refusal (a missing bench or Compose): no output, one reason
            cli_output.emit_leaf(TASKS_RUN_KIND, None, status="failed", reason=exc.code)
        raise
    _emit_tasks_document(args, result, complete=True)


def _emit_tasks_document(args: argparse.Namespace, result: dict, *, complete: bool,
                         input_error: str | None = None) -> None:
    """The --json document: the run's output under data, its files under artifacts, its cost from the harness rows."""
    from dokimi import cli_output

    output = result["output"]
    reason = input_error
    error, next_steps = None, []
    if input_error is not None:
        error = cli_output.error_object("input", input_error)
        next_steps = cli_output.input_help_steps(cli_output.input_help_argv(args))
    elif not complete:
        reason = "the run is incomplete or a null check failed; see stderr"
    elif args.dry_run:
        reason = "dry run: no model was called; the artifact and report were written"
    cost = cli_output.cost_of() if args.dry_run else _tasks_cost(output, command_template=args.command_template)
    cli_output.emit_leaf(TASKS_RUN_KIND, output, status="complete" if complete else "failed", reason=reason,
                         cost=cost, artifacts=result.get("artifacts") or None, error=error, next_steps=next_steps)


def _tasks_cost(output: dict, *, command_template: str | None):
    """Sum the known spend and count model-backed cells, including custom command overrides."""
    from dokimi import cli_output
    from dokimi.harnesses.registry import is_model_free

    per_harness = output["summary"]["per_harness"]
    model_harnesses = {name for name in per_harness if command_template or not is_model_free(name)}
    calls = sum(
        1 for row in output["results"]
        if row["harness"] in model_harnesses and (
            command_template or not _refused_before_solve(row.get("metrics", {}))
        )
    )
    if not calls:
        return cli_output.cost_of()

    rows = [row for name, row in per_harness.items() if name in model_harnesses]
    spent = round(sum((row.get("cost", {}).get("total_cost_usd") or 0.0) for row in rows), 6)
    priced = sum(row.get("cost", {}).get("cost_known_n", 0) for row in rows) == calls
    return cli_output.cost_of(spent_usd=spent, calls=calls, priced=priced)


def _refused_before_solve(metrics: dict) -> bool:
    """Use explicit Docker phase evidence, retaining the legacy unresolved-env marker."""
    return metrics.get("solver_started") is False or bool(metrics.get("unresolved_env"))


def _run_tasks(args: argparse.Namespace, result: dict) -> None:
    from .tasks_checkpoint import locked_run

    if getattr(args, "resume", False):
        from dokimi.commands.harness_rundir import refuse_in_a_run

        refuse_in_a_run("--out-dir", _output_dir(args))  # before the lock file is made there
        with locked_run(_output_dir(args)):
            _run_task_matrix(args, result)
    else:
        _run_task_matrix(args, result)


def _run_task_matrix(args: argparse.Namespace, result: dict) -> None:
    from dokimi.harnesses import TaskSuiteRunner

    home = _run_home(args)
    # a run directory stages the --swe-bench rows once it is open: a directory written before is refused
    staged = _swebench_rows(args) if home is not None and args.swe_bench else []
    tasks = [task for task, _ in staged] if staged else _select_tasks(args)
    harnesses = _harness_list(args)
    runner = TaskSuiteRunner(
        tasks=tasks,
        harnesses=harnesses,
        model=args.model,
        baseline_harness=args.baseline_harness,
        output_root=_output_dir(args),
        command_template=args.command_template,
        dry_run=args.dry_run,
        repeats=args.repeats,
        network=tuple(args.network),
    )
    try:
        runner.validate_harnesses()
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    if home is None:
        output = _execute(runner, args)
        out_json = Path(args.out_json) if args.out_json else _output_dir(args) / TASK_RUNS_FILE
        _save_outputs(args, output, result, out_json, Path(args.out_md) if args.out_md else out_json.with_suffix(".md"))
    else:
        output = _run_in_dir(args, runner, home, result, staged)
    _print_summary(output)
    null_ok = _print_null_check(output) if "docker-null" in harnesses and not args.dry_run else True
    _check_completion(output, dry_run=args.dry_run)
    if not null_ok:
        sys.exit(EXIT_FAILURE)


def _harness_list(args: argparse.Namespace) -> list[str]:
    harnesses = [h.strip() for h in args.harnesses.split(",") if h.strip()]
    if not harnesses:
        raise InputError("No harnesses selected. Pass --harness codex,claude-code.")
    _refuse_repeats("harness", harnesses)
    if args.baseline_harness and args.baseline_harness not in harnesses:
        print(f"Also running baseline harness: {args.baseline_harness}")
        harnesses.insert(0, args.baseline_harness)
    if "docker-null" in harnesses and "docker-oracle" not in harnesses:
        raise InputError("docker-null gives a verdict only with its oracle: add docker-oracle to --harness.")
    for mismatch in _launch_mismatches(harnesses, args.baseline_harness):
        print(f"WARNING: {mismatch}; their pass rates come from different sandboxes and "
              "should not be compared", file=sys.stderr)
    return harnesses


def _run_home(args: argparse.Namespace) -> Path | None:
    """The run directory, ``--out-dir`` (docs/run-directories.md), checked before anything runs; None without
    --out-dir, and with --resume, whose journal is the existing --out-dir: then the output directory and the
    --out and --out-md files are refused in a run directory, which they would overwrite."""
    from dokimi.commands.arms_rundir import _copies
    from dokimi.commands.harness_rundir import checked_dir, refuse_outputs_in_a_run

    out_json, out_md = _copies(args)  # --out alone puts the report beside it, as without a run directory
    if args.output_dir is None or getattr(args, "resume", False):  # _run_tasks checked --resume's directory
        default = DEFAULT_OUT_DIR if args.output_dir is None else None
        refuse_outputs_in_a_run(default, [("--out", out_json), ("--out-md", out_md)])
        return None
    return checked_dir(args.output_dir, [("--out", out_json), ("--out-md", out_md)])


def _run_in_dir(args: argparse.Namespace, runner, home: Path, result: dict, staged: list) -> dict:
    """The matrix in the run directory ``home``, the ``staged`` --swe-bench rows written in it first: its plan, a
    result.v1 status per cell as it ends, task_runs.json and its report beside the cells' directories; then the --out
    and --out-md copies."""
    from dokimi.commands.arms_rundir import _copies
    from dokimi.commands.harness_rundir import copy_out, open_dir, refuse_own_names
    from dokimi.runs.harness_plan import record_task, tasks_plan

    own = (TASK_RUNS_FILE, Path(TASK_RUNS_FILE).with_suffix(".md").name, SWE_BENCH_DIR)
    refuse_own_names(home, "task", (task.name for task in runner.tasks), own)
    out_json = home / TASK_RUNS_FILE
    with open_dir(home) as run:
        _stage(staged)  # the --swe-bench rows checked before the directory was opened
        run.write_plan(tasks_plan({task.name: task.path for task in runner.tasks}, runner.harnesses,
                                  model=runner.model, repeats=runner.repeats, command_template=runner.command_template,
                                  network=runner.network, reason="--swe-bench" if args.swe_bench else "--tasks or --all"))
        runner.on_row = lambda row: record_task(run, row, dry_run=args.dry_run)
        output = _execute(runner, args)
        run.add_artifact("task_runs", out_json)
        _save_outputs(args, output, result, out_json, out_json.with_suffix(".md"))
    for src, dst in zip((out_json, out_json.with_suffix(".md")), _copies(args), strict=True):
        copy_out(src, dst)
    print(f"Run directory: {home}")
    return output


def _execute(runner, args: argparse.Namespace) -> dict:
    from dokimi.harnesses import PreflightError

    try:
        from .tasks_checkpoint import run_matrix
        return run_matrix(runner, getattr(args, "resume", False))
    except PreflightError as exc:
        # A missing tool (bench, Compose v2): one line, not a traceback.
        raise SystemExit(f"Error: {exc}") from None


def _save_outputs(args: argparse.Namespace, output: dict, result: dict, out_json: Path, out_md: Path) -> None:
    """Save the task_runs artifact and its report, naming both in ``result`` for the --json document."""
    from dokimi.artifacts import save_artifact
    from dokimi.commands._output import write_report_text
    from dokimi.report.task_runs_report import render_task_runs_report

    artifacts: dict[str, str] = {}
    result.update(output=output, artifacts=artifacts)
    try:
        save_artifact("task_runs", output, out_json)
    except OSError as exc:
        raise InputError(f"cannot write {out_json}: {exc}") from exc
    print(f"Saved task run artifact: {out_json}")
    artifacts["task_runs"] = str(out_json)
    try:
        out_md.parent.mkdir(parents=True, exist_ok=True)
        write_report_text(out_md, render_task_runs_report(output))
    except OSError as exc:
        raise InputError(f"cannot write {out_md}: {exc} (the artifact is saved at {out_json})") from exc
    print(f"Saved task run report:   {out_md}")
    artifacts["report"] = str(out_md)


def register(sub, positive_int, eval_sub) -> None:
    """Add the `tasks` subcommand group (run, harnesses) and, under `eval`, `tasks list` and `inspect`."""

    tasks_p = sub.add_parser(
        "tasks",
        help="Run executable coding tasks through Codex, Claude Code, or terminal-bench harnesses",
    )
    tasks_sub = tasks_p.add_subparsers(dest="tasks_cmd", required=True)

    from .tasks_checkpoint import add_regrade
    add_regrade(tasks_sub)

    # eval tasks list (#94 M1)
    eval_tasks_sub = eval_sub.add_parser("tasks", help="Eval tasks: list them, generate repository tasks").add_subparsers(
        dest="eval_tasks_cmd", required=True)
    list_p = eval_tasks_sub.add_parser("list", help="List task metadata (terminal-bench, or exploration tasks)")
    list_p.add_argument("--tasks-root", default=None, help=_TASKS_ROOT_HELP)
    cli_flags.add(list_p, "output", "--format", choices=("terminal-bench", "localization"),
                  default="terminal-bench",
                  help="terminal-bench: the task directories under --tasks-root; localization: the exploration "
                  "task YAMLs (--tasks-root and --repo-root, as `explore list` took them)")
    list_p.add_argument("--repo-root", default=None, dest="repo_root",
                        help="--format localization: the tree a task is scored against when its YAML omits repo_root")
    list_p.set_defaults(func=cmd_tasks_list)

    from .tasks_generate import add_parser as add_generate_parser

    add_generate_parser(eval_tasks_sub, positive_int)
    from dokimi.commands.usage_tasks import register as register_usage_tasks

    register_usage_tasks(eval_tasks_sub)

    # eval inspect (#94 M1)
    inspect_p = eval_sub.add_parser(
        "inspect",
        help="Detect the eval-task format of a file or directory tree and report its structure (no run)",
    )
    inspect_p.add_argument("path", help="A task directory, a dataset file, or a tree holding either")
    inspect_p.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout (the task_inspect.v1 report under data)")
    inspect_p.add_argument("--out", default=None, help="Write the task_inspect.v1 report to this file")
    inspect_p.set_defaults(func=cmd_tasks_inspect, emits_cli_output=True, cli_kind="eval inspect")

    harnesses_p = tasks_sub.add_parser("harnesses", help="List known coding harness aliases")
    harnesses_p.set_defaults(func=cmd_tasks_harnesses)

    run_p = tasks_sub.add_parser("run", help="Run selected tasks through one or more harnesses")
    group = run_p.add_mutually_exclusive_group(required=True)
    group.add_argument("--tasks", default="", help="Comma-separated task names or paths")
    group.add_argument("--all", action="store_true", help="Run all discovered tasks")
    cli_flags.add(run_p, "harness", "--harness", required=True, dest="harnesses",
                  action=cli_flags.JoinedValues, metavar="NAME",
                  help=("Harness ids, repeatable or comma-separated: codex, claude-code, terminal-bench:<agent>, "
                        "docker-oracle, docker-null (docker-null needs docker-oracle; exit 1 unless every task "
                        "passes both)"))
    run_p.add_argument("--baseline-harness", default=None, dest="baseline_harness",
                       help="Harness the others are compared against (added first if absent from --harness)")
    run_p.add_argument("--model", default=None, help="Model ref passed to the harness")
    run_p.add_argument("--tasks-root", default=None, help=_TASKS_ROOT_HELP)
    run_p.add_argument(
        "--swe-bench", default=None, dest="swe_bench", metavar="FILE",
        help=("A SWE-bench dataset (.jsonl or .json rows); --tasks names instance ids. "
              "Each row runs in its prebuilt swebench/sweb.eval.* image (docker-* harnesses)."),
    )
    cli_flags.add(run_p, "output", "--out-dir", default=None, dest="output_dir",
                  help="Run directory: new or empty, it gets run.json, the plan, the result and the per-task run "
                  "output (docs/run-directories.md). Without it the output goes to results/task-runs, with no "
                  "run directory; with --resume it is the journal's directory, as before, outside every run directory")
    cli_flags.add(run_p, "output", "--out", default=None, dest="out_json",
                  help="task_runs JSON path (default: task_runs.json in --out-dir); with --out-dir, a copy of the file "
                  "written there")
    run_p.add_argument("--resume", action="store_true", help="Journal Docker attempts and reuse completed cells from --out-dir")
    run_p.add_argument("--out-md", default=None, dest="out_md",
                       help="Markdown report path (default: alongside --out)")
    cli_flags.add(
        run_p, "reps", "--reps", type=positive_int, default=1, dest="repeats", metavar="N",
        help="Run each (task, harness) cell N times for pass-rate/cost variance (default: 1)",
    )
    run_p.add_argument(
        "--command-template",
        default=None,
        help=(
            "Override command for every harness. Placeholders: {task_path}, {task}, "
            "{model}, {output_dir}, {prompt}, {prompt_quoted}."
        ),
    )
    run_p.add_argument(
        "--network", action="append", default=[], metavar="[PHASE=]MODE[:hosts]",
        help=(
            "Network for a docker-* phase (build, solve, verify, or all). Bare none or public applies to "
            "every phase. For an allowlist, specify solve or verify, e.g. solve,verify=allowlist:pypi.org. "
            "Repeatable; overrides the task's own network_mode. "
            "Default build=public solve=none verify=none"
        ),
    )
    run_p.add_argument(
        "--dry-run", action="store_true", help="Build artifact without invoking agents"
    )
    cli_flags.add(run_p, "output", "--json", action="store_true",
                  help="Print cli_output.v1 on stdout (the run's output under data)")
    run_p.set_defaults(func=cmd_tasks_run, emits_cli_output=True, cli_kind=TASKS_RUN_KIND)
