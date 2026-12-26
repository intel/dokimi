# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""explore subcommand group: run the ExploreBench localization track."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import NoReturn

from dokimi import cli_flags
from dokimi.files import InputError

_TASKS_ROOT_HELP = (
    "Directory of exploration task YAML files (default: data/explore_tasks of a "
    "source checkout; an installed package has none and needs this flag)"
)
_REPO_ROOT_HELP = (
    "Tree a task is scored against when its YAML omits repo_root: "
    "(default: the dokimi source checkout, which is only right for the "
    "self-dogfooding tasks bundled there; an installed package needs this flag)"
)


def _no_tasks(root: Path | None) -> NoReturn:
    if root is not None and not root.is_dir():
        raise InputError(f"--tasks-root is not a directory: {root}")
    where = f"under {root}" if root is not None else "in the bundled data/explore_tasks"
    raise InputError(f"No explore tasks {where}. Pass --tasks-root <dir> of task YAML files.")


def list_localization_tasks(args: argparse.Namespace) -> None:
    """`eval tasks list --format localization` (#94 M1): the exploration task YAMLs under --tasks-root."""
    from dokimi.explore import discover_explore_tasks

    root = Path(args.tasks_root) if args.tasks_root else None
    default_repo_root = Path(args.repo_root) if getattr(args, "repo_root", None) else None
    try:
        tasks = discover_explore_tasks(root, default_repo_root=default_repo_root)
    except (FileNotFoundError, ValueError) as exc:  # a task file that cannot be read or parsed
        raise InputError(str(exc)) from exc
    if not tasks:
        _no_tasks(root)
    for task in tasks:
        n_refs = len(task.references)
        print(f"{task.id}\t{task.product}\t{n_refs} ref(s)\t{task.query[:60]}")


def _build_arms(specs: list[str], output_root: Path):
    """Map arm specs to per-task explorer factories.

    Supported specs:
      ``oracle``            — cite exactly the task's references (a ceiling).
      ``empty``             — return an empty answer (a floor).
      ``command:<template>``— run a CLI explorer ({query}/{query_quoted}/
                              {repo_root}/{output_dir} placeholders).
    """
    from dokimi.explore import CommandExplorer, StaticExplorer

    arms: dict = {}
    for spec in specs:
        if spec == "oracle":
            arms[spec] = lambda task: StaticExplorer.from_references(task.references)
        elif spec == "empty":
            arms[spec] = lambda task: StaticExplorer(
                "<final_answer>\n</final_answer>", name="empty"
            )
        elif spec.startswith("command:"):
            template = spec[len("command:"):]
            if not template:
                raise InputError("'command:' arm requires a template")

            def _factory(task, _template=template, _spec=spec):
                return CommandExplorer(
                    _template,
                    name=_spec,
                    output_root=output_root / task.id / _safe(_spec),
                )

            arms[spec] = _factory
        else:
            raise InputError(f"Unknown explore arm: '{spec}'. Valid: oracle, empty, command:<template>")
    return arms


DEFAULT_OUT_DIR = "results/explore-runs"  # without --out-dir: no run directory, the output where it always was
EXPLORE_RUNS_FILE = "explore_runs.json"


def _check_report_writable(out_md: str | None) -> None:
    """Refuse an --out-md that cannot be written (exit 2, quickstart "Exit codes") before the run writes anything."""
    if out_md:
        from dokimi.commands._output import check_artifact_output

        check_artifact_output(out_md, replace_read_only=False, keep_parents=False)


def _selected_tasks(args: argparse.Namespace) -> list:
    from dokimi.explore import discover_explore_tasks, load_explore_task

    root = Path(args.tasks_root) if args.tasks_root else None
    default_repo_root = Path(args.repo_root) if getattr(args, "repo_root", None) else None
    try:
        if args.all:
            tasks = discover_explore_tasks(root, default_repo_root=default_repo_root)
        else:
            ids = [t.strip() for t in (args.tasks or "").split(",") if t.strip()]
            tasks = [
                load_explore_task(t, root=root, default_repo_root=default_repo_root) for t in ids
            ]
    except (FileNotFoundError, ValueError) as exc:  # a task file that cannot be read or parsed
        raise InputError(str(exc)) from exc
    if not tasks:
        if args.all:
            _no_tasks(root)
        raise InputError("No tasks selected. Pass --tasks <id[,id]> or --all.")
    return tasks


def cmd_explore_run(args: argparse.Namespace) -> None:
    from dokimi.explore import ExploreRunner

    tasks = _selected_tasks(args)
    arms_value = "oracle,empty" if args.arms is None else args.arms
    specs = [s.strip() for s in arms_value.split(",") if s.strip()]
    if not specs:
        raise InputError("No arms selected. Pass --arm oracle,empty[,command:<tmpl>].")
    output_root = Path(args.output_dir or DEFAULT_OUT_DIR)
    _check_report_writable(args.out_md)
    arms = _build_arms(specs, output_root)
    home = _run_home(args, tasks)

    runner = ExploreRunner(
        tasks=tasks,
        arms=arms,
        model=args.model,
        baseline_arm=args.baseline_arm,
        output_root=output_root,
    )
    if home is None:
        output = runner.run()
        _save_outputs(args, output, Path(args.out_json) if args.out_json else output_root / EXPLORE_RUNS_FILE)
    else:
        output = _run_in_dir(args, runner, home)
    _print_summary(output)


def _run_home(args: argparse.Namespace, tasks: list) -> Path | None:
    """The run directory, ``--out-dir`` (docs/run-directories.md), checked before any arm runs; None without it:
    then the output directory and the --out and --out-md files are refused in a run directory, which they would
    overwrite."""
    from dokimi.commands.harness_rundir import checked_dir, refuse_outputs_in_a_run, refuse_own_names

    if args.output_dir is None:
        refuse_outputs_in_a_run(DEFAULT_OUT_DIR, [("--out", args.out_json), ("--out-md", args.out_md)])
        return None

    ids = [task.id for task in tasks]
    repeated = sorted({i for i in ids if ids.count(i) > 1})
    if repeated:  # a plan's cell ids are unique, and two command arms would write one directory
        raise InputError(f"Repeated task: {', '.join(repeated)}. List each once with --out-dir.")
    home = checked_dir(args.output_dir, [("--out", args.out_json), ("--out-md", args.out_md)])
    refuse_own_names(home, "task", (task.id for task in tasks), (EXPLORE_RUNS_FILE,))
    return home


def _run_in_dir(args: argparse.Namespace, runner, home: Path) -> dict:
    """The arms in the run directory ``home``: its plan, a result.v1 status per cell as it ends, explore_runs.json
    beside the command arms' directories; then the --out copy and the --out-md report."""
    from dokimi.commands.harness_rundir import copy_out, open_dir
    from dokimi.runs.harness_plan import explore_plan, record_explore

    out_json = home / EXPLORE_RUNS_FILE
    plan = explore_plan([(task.id, task.path, task.repo_root) for task in runner.tasks], list(runner.arms),
                        model=runner.model, home=home)  # before the run directory: a tree it cannot read is exit 2
    with open_dir(home) as run:
        run.write_plan(plan)
        runner.on_row = lambda row: record_explore(run, row)
        output = runner.run()
        run.add_artifact("explore_runs", out_json)
        _save_outputs(args, output, out_json, report=False)
    copy_out(out_json, args.out_json)
    _write_report(args, output)
    print(f"Run directory: {home}")
    return output


def _save_outputs(args: argparse.Namespace, output: dict, out_json: Path, *, report: bool = True) -> None:
    from dokimi.artifacts import save_artifact

    try:
        save_artifact("explore_runs", output, out_json)
    except OSError as exc:
        raise InputError(f"cannot write {out_json}: {exc}") from exc
    print(f"Saved explore run artifact: {out_json}")
    if report:
        _write_report(args, output)


def _write_report(args: argparse.Namespace, output: dict) -> None:
    if args.out_md:
        from dokimi.report.exploration_report import render_explore_report
        from dokimi.commands._output import write_text_or_exit

        write_text_or_exit(Path(args.out_md), render_explore_report(output))
        print(f"Saved exploration report: {args.out_md}")


def _print_summary(output: dict) -> None:
    for arm, stats in output["summary"]["per_arm"].items():
        print(
            f"{arm}: n={stats['n']} "
            f"file_f1={_fmt(stats['avg_file_f1'])} line_f1={_fmt(stats['avg_line_f1'])} "
            f"validity={_fmt(stats['avg_citation_validity_rate'])}"
        )
    for arm, cmp_row in output["summary"]["comparisons"].items():
        print(
            f"{arm} vs {cmp_row['baseline_arm']}: "
            f"file_f1 Δ {_fmt_delta(cmp_row['file_f1_delta'])}"
        )


def _fmt(value) -> str:
    return f"{value:.3f}" if isinstance(value, (int, float)) else "n/a"


def _fmt_delta(value) -> str:
    return f"{value:+.3f}" if isinstance(value, (int, float)) else "n/a"


def _safe(text: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in text)


def register(sub, positive_int) -> None:
    """Add the `explore` subcommand group."""
    explore_p = sub.add_parser(
        "explore",
        help="Run exploration-only localization tasks (ExploreBench)",
    )
    explore_sub = explore_p.add_subparsers(dest="explore_cmd", required=True)
    # `explore list` moved to `eval tasks list --format localization` (#94 M1).

    run_p = explore_sub.add_parser("run", help="Run exploration tasks through arms")
    run_p.add_argument("--tasks", default=None, help="Comma-separated task ids")
    run_p.add_argument("--all", action="store_true", help="Run every discovered task")
    run_p.add_argument("--tasks-root", default=None, help=_TASKS_ROOT_HELP)
    run_p.add_argument("--repo-root", default=None, dest="repo_root", help=_REPO_ROOT_HELP)
    cli_flags.add(run_p, "arm", "--arm", dest="arms", action=cli_flags.JoinedValues, metavar="ARM",
                  help="Arm: oracle, empty, command:<template>; repeatable or comma-separated "
                  "(default: oracle,empty)")
    run_p.add_argument("--baseline-arm", default=None,
                       help="Baseline arm for deltas. Deltas are omitted if the baseline is absent from the run or unspecified")
    run_p.add_argument("--model", default=None, help="Model for the explore runner, recorded in the run (default: none)")
    cli_flags.add(run_p, "output", "--out-dir", dest="output_dir", default=None,
                  help="Run directory: new or empty, it gets run.json, the plan, the result and the run output "
                  "(docs/run-directories.md). Without it the output goes to results/explore-runs, with no run "
                  "directory")
    cli_flags.add(run_p, "output", "--out", dest="out_json", default=None,
                  help="explore_runs JSON path (default: explore_runs.json in --out-dir); with --out-dir, a copy of the file "
                  "written there")
    run_p.add_argument("--out-md", default=None, help="Also render a Markdown report")
    run_p.set_defaults(func=cmd_explore_run)
