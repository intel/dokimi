# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""eval check / eval tasks generate --from replay|prs|history / repo run / repo report / repo compare: the
repository-mode runner (contract §3, §4, §4.3, §4.5, §4.6, §4.8)."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from dokimi.repos.manifest import RepoManifest

from dokimi.atomic_write import write_text_atomic
from dokimi import cli_flags
from dokimi.cli_types import docker_cpus, positive_usd
from dokimi import docker_cmd
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE, EXIT_INFRA
from dokimi.repos.container import DEFAULT_NAME_PREFIX, NAME_PREFIX_RE
from dokimi.repos.harness_profile import DELEGATION_MODES
from dokimi.repos.source import SourceArgumentError, tree_path
from dokimi.repos.task_source import (
    check_exported_task_json_links as _check_exported_task_json_links,
    check_task_json_links as _check_task_json_links,
)
from dokimi.digest import tree_digest
from dokimi.files import InputError
from dokimi.commands._shared import run_errors
from dokimi.commands.repo_run_caches import _check_cache_flags, _check_cache_paths, _pair
from dokimi.commands.repo_run_cleanup import _removed_on_failure, hold_batch
from dokimi.commands.repo_run_reports import cmd_repo_compare, cmd_repo_report
from dokimi.repos.sign_in import NotSignedIn, check_container_signed_in
from dokimi.repos.sign_in import add_flag as add_preflight_flag, apply_flag as apply_preflight_flag


class BatchExit(SystemExit):
    """A `repo run` that exits before its batch summary exists (exit 1 or 5), with its ✗ line as ``message``: the
    ``--json`` document names it. Printed and raised as the plain ``sys.exit`` it replaces when nothing catches it."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(code)
        self.message = message


def refuse_typed(source, args: argparse.Namespace) -> None:
    """Exit 2 for what the user typed, and for a ``--manifest`` or ``--suite`` leaving the tree.
    Task links are checked in ``_context``; other tree paths fail later, with exit 1."""
    from dokimi.repos.source import check_pinned_root

    try:
        check_pinned_root(source)
    except SourceArgumentError as exc:
        raise InputError(str(exc)) from exc
    except ValueError as exc:  # SourceError: git cannot read the pinned path; or a prefix that is not UTF-8
        print(f"✗ {exc}", file=sys.stderr)
        raise BatchExit(EXIT_FAILURE, str(exc)) from exc
    if args.manifest and not args.manifest_file:
        _refuse_escape(args.manifest)
    if getattr(args, "suite", None) is not None:  # an empty path is given, not omitted: refused below, not skipped
        _refuse_escape(args.suite)


def _refuse_escape(path: str) -> None:
    """Exit 2 for a path that leaves the tree, as the host reads it."""
    if os.path.splitdrive(path)[0]:  # `D:/x`, `D:x`, `//host/share/x`: no `/` check sees a drive
        raise InputError(f"path escapes the repository: {path}")
    try:  # as the host reads it: on Windows `..\x` is `../x`, also for a pinned tree, which is read with `/`
        tree_path(os.path.normpath(path).replace(os.path.sep, "/"))
    except SourceArgumentError as exc:
        raise InputError(f"path escapes the repository: {path}") from exc


def _read_inputs(args: argparse.Namespace, source):
    """The source tree, its manifest and the ``--suite`` file: the reads that need no output directory.
    Both commands do them before they create one, so a refusal of ``--manifest`` or ``--suite``, or of a manifest
    that is not runnable or declares no ``image``, leaves nothing."""
    from ._shared import cache_dir_from_args
    from .repo import manifest_for_tree, open_listed

    tree = open_listed(source, cache_dir_from_args(args))
    manifest = manifest_for_tree(tree, args)
    suite = None
    if args.suite is not None:
        from dokimi.repos.suite import load_suite

        suite = load_suite(tree, args.suite, args.allow_floating_suite_revs)
    from dokimi.repos.manifest import require_runnable

    _check_task_json_links(tree, manifest)  # refuse task paths that leave the source repository
    require_runnable(manifest)
    if manifest.image is None:
        raise ValueError(f"{manifest.path} declares no `image`; entry points and agents run in it")
    return tree, manifest, suite


def _context(args: argparse.Namespace, out: Path, source, pin: bool = False, inputs=None):
    """Source, manifest, exported eval dir, image and caches shared by `eval check` and `run`.

    ``inputs`` is the result of :func:`_read_inputs`, read by the caller before ``out`` was created; without it
    ``_context`` reads them itself.

    With ``pin`` (a batch), the batch keeps the eval tree it started with: a later invocation
    from another revision would grade new cells with other graders, so it is refused. A working
    tree has no revision, so the batch is pinned to the digests of its eval dir and of the image
    (whose tag is the build context's digest). ``source`` is the source as typed (``parse_source``), already refused
    by :func:`refuse_typed` when the user mistyped it.
    """
    from dokimi.repos.container import DockerRunner
    from dokimi.repos.grading import EvalContext
    from dokimi.repos.graders import graders_digest
    from dokimi.repos.runner import slug
    from dokimi.repos.source import default_cache_dir
    from dokimi.repos.workspace import export_build_context, export_eval_dir, source_git_dir

    from ._shared import cache_dir_from_args

    tree, manifest, suite_file = inputs or _read_inputs(args, source)
    assert manifest.image is not None  # nosec B101 - _read_inputs refused a manifest without one
    _check_cache_paths(args, manifest)  # before the export and the image build (#826)
    git_dir = source_git_dir(source, tree, cache_dir_from_args(args))
    content = out / "_eval" / "content"
    # a pinned batch keeps its content until the pin is checked
    staged = export_eval_dir(tree, manifest, content.with_name("content.next") if pin else content)
    _check_exported_task_json_links(staged, manifest)
    _require_grade(staged, manifest, args.task)  # before the pin and the image build
    suite = _suite_bases(suite_file, staged, manifest, cache_dir_from_args(args))  # its pins go in the batch pin
    cpus = getattr(args, "cpus", None)
    prefix = getattr(args, "container_prefix", DEFAULT_NAME_PREFIX)
    runner = DockerRunner(args.docker, name_prefix=prefix, cpus=cpus)
    image, ctx_dir = args.image, None
    if not image:
        sha = getattr(tree, "sha", None)
        if sha is None:  # a working tree: tag by what is built, or an edited Dockerfile reuses a stale image
            ctx_dir = export_build_context(tree, manifest, out / "_eval" / "build-context")
            tag = "worktree-" + tree_digest(ctx_dir)[:12]
        else:
            tag = sha[:12]
        image = f"dokimi/{slug(manifest.id).lower()}:{tag}"
    elif not runner.image_exists(image):
        raise ValueError(f"--image {image} does not exist")
    if pin:
        stamp: dict[str, Any] = {"tree": tree.label, "eval_dir": tree_digest(staged), "image": image, "cpus": cpus}
        stamp.update(_suite_pin(suite))
        if _uses_builtin_graders(staged, manifest):  # else no score depends on them: an upgrade keeps the batch
            stamp["graders"] = graders_digest()
        _pin_batch(out, stamp)
        shutil.rmtree(content, ignore_errors=True)
        staged.rename(content)
    if not args.image and (args.rebuild_image or not runner.image_exists(image)):
        print(f"building {image} from {tree.label} (tasks removed)", file=sys.stderr)
        ctx_dir = ctx_dir or export_build_context(tree, manifest, out / "_eval" / "build-context")
        runner.build(ctx_dir, ctx_dir / manifest.image.dockerfile, image, args.build_network,
                     timeout_s=args.build_timeout)
    if ctx_dir is not None:
        shutil.rmtree(ctx_dir)
    overrides = dict(_pair(c) for c in args.cache or ())
    cache_root = Path(args.cache_root) if args.cache_root else default_cache_dir().parent / "caches" / manifest.id
    caches = {}
    for c in manifest.image.caches:
        caches[c.name] = Path(overrides.get(c.name) or cache_root / c.name).resolve()
        caches[c.name].mkdir(parents=True, exist_ok=True)
    uses_source = any("{source_dir}" in v for v in manifest.entry_points.values())
    source_dir = Path(args.source_dir).resolve() if args.source_dir else (git_dir if uses_source else None)
    ctx = EvalContext(manifest=manifest, git_dir=git_dir, content_dir=content, image=image, runner=runner,
                      caches=caches, source_dir=source_dir, entry_timeout_s=args.grade_timeout, suite=suite)
    return ctx, tree


def _suite_bases(suite, content: Path, manifest: RepoManifest, cache_dir: Path | None):
    """The base checkouts of the loaded ``--suite`` file (contract §2.1), or None: every base is then in the eval
    source. The file itself is read by :func:`_read_inputs`."""
    if suite is None:
        return None
    from dokimi.repos.suite import SuiteError, resolve_suite
    from dokimi.repos.workspace import PrepError, load_tasks

    try:  # only the listed tasks are read: an unrelated malformed task.json is not this run's
        found = {t.id: t for t in load_tasks(content, manifest, list(suite.tasks))}
    except PrepError as exc:
        raise SuiteError(suite.path, [str(exc)]) from exc
    return resolve_suite(suite, {t: str(found[t].raw.get("base", "")) for t in suite.tasks}, cache_dir)


def _suite_pin(suite) -> dict[str, Any]:
    """The commit each suite repository resolved to and the task-to-repository mapping, for the batch pin:
    a resume with another suite file, or with none, is refused (``_pin_batch``)."""
    return {} if suite is None else {"suite": suite.pins, "suite_plan": suite.plan}


def _require_grade(content: Path, manifest: RepoManifest, ids: list[str] | None) -> None:
    """Refuse the selected tasks when one needs ``entry_points.grade`` and the manifest has none."""
    from dokimi.repos.manifest import ManifestError, TaskSummary, grade_problems
    from dokimi.repos.errors import TaskPathEscapeError
    from dokimi.repos.workspace import PrepError, load_tasks

    try:
        tasks = load_tasks(content, manifest, ids)
    except TaskPathEscapeError as exc:
        raise InputError(str(exc)) from exc
    except (OSError, ValueError, PrepError):
        return  # reported where the run loads its tasks
    graders = [(t.id, str(t.raw.get("grader") or "") if isinstance(t.raw, dict) else "") for t in tasks]
    problems = grade_problems(manifest, [TaskSummary(i, "", "", g, ()) for i, g in graders])
    if problems:
        raise ManifestError(manifest.path, problems)


def _uses_builtin_graders(content: Path, manifest: RepoManifest) -> bool:
    """Whether a task of the exported eval dir names a ``dokimi:`` grader; an unreadable task.json counts."""
    from dokimi.repos.graders import builtin_name
    from dokimi.repos.errors import TaskPathEscapeError
    from dokimi.repos.workspace import PrepError, load_tasks

    try:
        tasks = load_tasks(content, manifest, check_keys=False)
    except TaskPathEscapeError:
        raise
    except (OSError, ValueError, PrepError):  # PrepError: a task.json that is not JSON or nested too deeply (#975)
        return True
    return any(isinstance(t.raw, dict) and builtin_name(t.raw.get("grader")) is not None for t in tasks)


_SUITE_KEYS = ("suite", "suite_plan")


def _pin_batch(batch_dir: Path, pin: dict[str, Any]) -> None:
    path = batch_dir / "_eval" / "batch.json"
    if path.exists():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError) as exc:  # unreadable, bad JSON or UTF-8, deep nesting
            old = exc
        if not isinstance(old, dict):
            raise ValueError(f"batch {batch_dir.name} has an unreadable pin ({path}); use another --name")
        changed = [k for k in pin if old.get(k) != pin[k]]
        changed += [k for k in _SUITE_KEYS if k in old and k not in pin]  # a suite batch resumed without --suite
        if changed:
            was = ", ".join(f"{k} {old.get(k)}" for k in changed)
            now = ", ".join(f"{k} {pin.get(k, 'none')}" for k in changed)
            raise ValueError(f"batch {batch_dir.name} was run from {was}, not {now}; use another --name")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    stored = {k: v for k, v in pin.items() if k != "cpus" or v is not None}
    write_text_atomic(path, json.dumps(stored) + "\n")


def _progress(line: str) -> None:
    """One progress line, flushed: under a pipe (CI) stdout is block-buffered and the per-task
    lines would otherwise all appear when the command exits."""
    print(line, flush=True)


def cmd_eval_check(args: argparse.Namespace) -> None:
    """`eval check`: the self-check, or with --schema-only the manifest and task checks (`repo validate`, #94 M1)."""
    from .repo import cmd_repo_validate

    if args.controls:
        from .usage_tasks import control_check

        return control_check(args)
    if args.mode is not None:
        raise InputError("--mode needs --controls")
    if args.schema_only:
        for opt, dest, default in args.schema_refused:  # the self-check's options, which --schema-only would ignore
            if getattr(args, dest, default) != default:
                raise InputError(f"{opt} is for the self-check, which --schema-only skips")
        return cmd_repo_validate(args)
    if args.json or args.fail_on:
        raise InputError("--json and --fail-on need --schema-only")
    return cmd_repo_tasks_check(args)


def cmd_repo_tasks_check(args: argparse.Namespace) -> None:
    """Self-check (no LLM): null fails the gate, oracle passes it, the agent cannot see the tasks."""
    from dokimi.repos.arms import check_arms
    from dokimi.repos.host import validate_tasks
    from dokimi.repos.selfcheck import run_check
    from dokimi.repos.workspace import load_tasks, parse_arm

    from ._shared import parse_source

    out = Path(args.out).resolve()
    source = parse_source(args)
    refuse_typed(source, args)  # before the manifest, the image build and the tasks
    _check_cache_flags(args)  # before the source is opened
    with _removed_on_failure(out) as cleanup:  # a refusal or a failed docker step leaves no work directory (#2056)
        try:
            inputs = _read_inputs(args, source)  # the manifest and the suite, read before `out` is created
            cleanup.acquire()  # `out/_eval` is this run's from here, if it made it
            ctx, _ = _context(args, out, source, inputs=inputs)
            tasks = load_tasks(ctx.content_dir, ctx.manifest, args.task)
            arms = [a for spec in args.arm or () for a in spec.split(",") if a]
            check_arms([parse_arm(a) for a in arms], ctx.content_dir, tasks, ctx.git_dir, ctx.manifest.guidance_globs,
                       ctx.manifest.id, ctx.base_dirs())  # skill paths exist, catalogs hold each expected_skill
            if arms:
                print(f"{len(arms)} arm(s) ok: {', '.join(arms)}", file=sys.stderr)
            print(f"{len(tasks)} task(s), image {ctx.image}{' (warm: with network)' if args.warm else ''}",
                  file=sys.stderr)
            validate_tasks(tasks)  # a bad `host` or `useful` is a refusal, before `started` (run_check checks again)
            cleanup.started = True  # the tasks run next: an interrupt or a full disk keeps their logs
            results = run_check(ctx, tasks, out / "check", warm=args.warm, jobs=args.jobs, log=_progress)
        except InputError:  # a ValueError: a bad cache path is a usage error (2), not a failed run (1) (#826)
            raise
        except run_errors() as exc:
            print(f"✗ {exc}", file=sys.stderr)
            sys.exit(EXIT_FAILURE)
    bad = [r for r in results if r["verdict"] != "ok"]
    print(f"{len(results) - len(bad)}/{len(results)} ok; wrote {out / 'check' / 'check.json'}")
    unavailable = [r["task"] for r in bad if r.get("unsupported_by") == "suite"]
    if unavailable:  # the base's repository of --suite is missing: not checked, and not a failure
        print(f"{len(unavailable)} not checked, the repository of their base is missing: " + ", ".join(unavailable))
    if results and len(unavailable) == len(results):  # a gate that checked nothing is incomplete, not a pass
        print("✗ incomplete: no task was checked, the repository of every base is missing", file=sys.stderr)
        sys.exit(EXIT_FAILURE)
    allowed = [r for r in bad if args.allow_unsupported and r.get("unsupported_by") == "host"]
    if allowed:
        print(f"{len(allowed)} unsupported on this host, allowed by --allow-unsupported: "
              + ", ".join(r["task"] for r in allowed))
    if len(bad) > len(allowed) + len(unavailable):
        sys.exit(EXIT_FAILURE)
    if allowed and len(allowed) == len(results) - len(unavailable):  # every task that could be checked was passed by
        print(f"✗ incomplete: no task passed the self-check (0 ok, {len(allowed)} unsupported)", file=sys.stderr)
        sys.exit(EXIT_FAILURE)


def _read_pull_requests(path: str, key: str = "reviewThreads", what: str = "threads file") -> list:
    """The pull requests of ``path``; a file that cannot be read or parsed is a bad invocation: exit 2 (#2018)."""
    from dokimi.repos.replay import UnreadableFile, read_threads

    try:
        return read_threads(Path(path), key, what)
    except UnreadableFile as exc:
        raise InputError(str(exc)) from exc


def cmd_repo_tasks_replay(args: argparse.Namespace) -> None:
    """One dokimi:review_replay task per merged PR of a recorded threads file (contract §4.6; no LLM, no GitHub)."""
    from dokimi.repos.replay import DEFAULT_PROMPT, History, Options, build_all
    from dokimi.repos.workspace import source_git_dir

    from ._shared import cache_dir_from_args
    from .repo import _manifest_or_exit, open_listed
    from .tasks_inputs import read_prompt_file, task_source

    source = task_source(args)
    refuse_typed(source, args)  # before the input files: a source refusal is not masked by an unreadable one
    try:
        prs = _read_pull_requests(args.threads)
        prompt = read_prompt_file(args.prompt_file, DEFAULT_PROMPT)
        tree = open_listed(source, cache_dir_from_args(args))
        manifest = _manifest_or_exit(tree, args)
        opts = Options(out=Path(args.out), window=args.window, prompt=prompt, force=args.force, fetch=source.remote)
        outcomes = build_all(History(source_git_dir(source, tree, cache_dir_from_args(args))), manifest, prs, opts)
    except InputError:  # see cmd_repo_tasks_check (#826)
        raise
    except run_errors() as exc:
        print(f"✗ {exc}", file=sys.stderr)
        sys.exit(EXIT_FAILURE)
    for o in outcomes:
        what = f"{o.status} {o.task}: {o.n_gold} gold thread(s), {o.n_addressed} addressed" \
            if o.status == "written" else f"{o.status}{f' {o.task}' if o.task else ''}: {o.reason}"
        print(f"PR {o.pr}: {what}")
        for note in o.notes:
            print(f"  {note}")
    n = {k: sum(o.status == k for o in outcomes) for k in ("written", "kept", "skipped")}
    print(f"{n['written']} task(s) written, {n['kept']} kept, {n['skipped']} pull request(s) skipped; in {opts.out}")
    if not n["written"] and not n["kept"]:
        print("✗ no pull request gave a task", file=sys.stderr)
        sys.exit(EXIT_FAILURE)


def cmd_repo_tasks_authoring(args: argparse.Namespace) -> None:
    """One dokimi:hidden_tests task per merged PR of a recorded PR file (contract §4.8; no LLM, no GitHub)."""
    from dokimi.repos.replay import History
    from dokimi.repos.replay.authoring import Options
    from dokimi.repos.replay.authoring_prompt import DEFAULT_INSTRUCTION
    from dokimi.repos.replay.authoring_prs import build_all
    from dokimi.repos.workspace import source_git_dir

    from ._shared import cache_dir_from_args
    from .repo import _manifest_or_exit, open_listed
    from .tasks_inputs import read_prompt_file, task_source

    source = task_source(args)
    refuse_typed(source, args)  # before the input files: a source refusal is not masked by an unreadable one
    try:
        prs = _read_pull_requests(args.prs, "mergeCommit", "pull request file")
        text = read_prompt_file(args.prompt_file, DEFAULT_INSTRUCTION)
        tree = open_listed(source, cache_dir_from_args(args))
        manifest = _manifest_or_exit(tree, args)
        opts = Options(out=Path(args.out), max_lines=args.max_lines, instruction=text, force=args.force,
                       fetch=source.remote)
        outcomes = build_all(History(source_git_dir(source, tree, cache_dir_from_args(args))), manifest, prs, opts)
    except InputError:  # see cmd_repo_tasks_check (#826)
        raise
    except run_errors() as exc:
        print(f"✗ {exc}", file=sys.stderr)
        sys.exit(EXIT_FAILURE)
    for o in outcomes:
        d = o.dropped
        what = (f"{o.status} {o.task}: {o.n_hidden} hidden test file(s), {o.n_lines} line(s) outside the tests; "
                f"the prompt dropped {d.get('test_lines', 0)} line(s) naming a hidden test, "
                f"{d.get('code_blocks', 0)} quoted block(s), {d.get('links', 0)} link(s)") \
            if o.status == "written" else f"{o.status}{f' {o.task}' if o.task else ''}: {o.reason}"
        print(f"PR {o.pr}: {what}")
        for note in o.notes:
            print(f"  {note}")
    n = {k: sum(o.status == k for o in outcomes) for k in ("written", "kept", "skipped")}
    print(f"{n['written']} task(s) written, {n['kept']} kept, {n['skipped']} pull request(s) skipped; in {opts.out}")
    if not n["written"] and not n["kept"]:
        print("✗ no pull request gave a task", file=sys.stderr)
        sys.exit(EXIT_FAILURE)


def cmd_repo_run(args: argparse.Namespace) -> None:
    """Run agents on the tasks, grade every run, write one result.json per cell. With --json (#94 F2) stdout holds
    the one cli_output.v1 document and the run's own lines go to stderr."""
    apply_preflight_flag(args)
    if args.egress_proxy and args.agent_network:
        raise InputError("--egress-proxy gives the agent its own network; drop --agent-network")
    arms = [a for spec in args.arm for a in spec.split(",") if a]
    batch_dir = (Path(args.out) / args.batch).resolve()
    if args.json:
        return _run_document(args, arms, batch_dir)
    with contextlib.ExitStack() as lock:  # held until every cell is graded
        summary = _run_locked(args, arms, batch_dir, lock)
    _exit_of_batch(summary)


def _run_document(args: argparse.Namespace, arms: list[str], batch_dir: Path) -> None:
    """`repo run --json`: the batch's document, then the exit code the batch table gives it."""
    from dokimi import cli_output
    from dokimi.commands.repo_run_json import batch_document

    summary, stop = None, None
    try:
        with cli_output.quiet_stdout(), contextlib.ExitStack() as lock:
            summary = _run_locked(args, arms, batch_dir, lock)
        _exit_of_batch(summary)
    except SystemExit as exc:  # _exit_of_batch's code for a batch that ran, or a BatchExit before any summary
        stop = exc
    cli_output.emit(batch_document(args, batch_dir, summary, stop))
    if stop is not None:
        raise stop  # the document is printed; cli.main keeps the exit code


def _run_locked(args: argparse.Namespace, arms: list[str], batch_dir: Path, lock: contextlib.ExitStack) -> dict:
    from dokimi.repos.arms import check_arms
    from dokimi.repos.batch_ledger import pin_arms, pin_skills, write_skill_pin
    from dokimi.repos.bases import ConfigRefused, check_mcp_configs
    from dokimi.repos.container import DockerError
    from dokimi.repos.harness_profile import load_profile
    from dokimi.repos.login_carry import LoginError, with_login
    from dokimi.repos.choices import load_candidate_file
    from dokimi.repos.probes import load_probe_file
    from dokimi.repos.runner import AgentOptions, batch_lock, harness_version, run_batch, validate_tasks
    from dokimi.repos.selfcheck import ANCESTOR_NAMES, isolation_probe
    from dokimi.repos.workspace import load_tasks, parse_arm, source_git_dir

    from ._shared import cache_dir_from_args, parse_source
    from .repo import open_listed

    source = parse_source(args)  # as typed, before the build and the pin: a usage error
    refuse_typed(source, args)  # before the arms and the harness
    _check_cache_flags(args)  # before `pin_arms` opens the source
    try:
        parsed = [parse_arm(a) for a in arms]  # before the image build: a typo or an unreadable patch fails now
        profile = with_login(load_profile(args.harness)) if args.carry_login else load_profile(args.harness)
        probes = load_probe_file(args.probes) if args.probes else None  # a bad file fails before the containers start
        candidates = load_candidate_file(args.candidates) if args.candidates else None
        profile.tool_args(args.tools, args.delegation)  # a profile that cannot turn subagents off: refuse now
        harness_bin = _harness_bin(args.bin or profile.bin)
        arms = pin_arms(parsed, source_git_dir(source, open_listed(source, cache_dir_from_args(args)), cache_dir_from_args(args)),
                        args.source)
        inputs = _read_inputs(args, source)  # a bad --manifest or --suite is refused before the batch is created
        hold_batch(lock, batch_lock(batch_dir), batch_dir, profile.trace)  # before _context, which rewrites _eval/content
        ctx, _ = _context(args, batch_dir, source, pin=True, inputs=inputs)
        tasks = load_tasks(ctx.content_dir, ctx.manifest, args.task)
        check_arms(arms, ctx.content_dir, tasks, ctx.git_dir, ctx.manifest.guidance_globs, ctx.manifest.id,
                   ctx.base_dirs())  # skill paths exist, catalogs hold each expected_skill
        check_mcp_configs(ctx.git_dir, tasks, profile, args.tools, ctx.base_dirs())  # a malformed .mcp.json fails here, not in every cell
        skill_pin = pin_skills(batch_dir, arms, ctx.content_dir)  # a resume may not swap an arm's skills
        validate_tasks(tasks)  # refuse malformed host requirements before containers start
        options = [AgentOptions(profile=profile, model=m, harness_bin=harness_bin, agent_network=args.agent_network,
                                egress_proxy=args.egress_proxy,
                                tools=args.tools, delegation=args.delegation, timeout_s=args.timeout,
                                max_turns=args.max_turns, budget_usd=args.budget, probes=probes, candidates=candidates,
                                canaries=args.canaries, commit_per_cell=args.commit_per_cell) for m in args.model]
        _refuse_before_any_cell(ctx, tasks, options[0])
        version = harness_version(ctx, options[0], batch_dir / "_eval")
        for opt in options:
            opt.harness_version = version
        names = tuple(dict.fromkeys(ANCESTOR_NAMES + profile.guidance_names))
        problems = isolation_probe(ctx, tasks, batch_dir / "_eval" / "probe", names)
        if problems:
            raise ValueError("the agent's container is not isolated: " + "; ".join(problems))
        print(f"{profile.name} {version} in {ctx.image}; {len(tasks)} task(s) x {len(arms)} arm(s) x "
              f"{len(options)} model(s) x {args.reps} rep(s) -> {batch_dir}", file=sys.stderr)
        if skill_pin is not None:
            write_skill_pin(batch_dir, skill_pin)
        label_host = ctx.manifest.label_host if args.label_host is None else args.label_host  # the flag overrides
        summary = run_batch(ctx, tasks, arms, options, args.reps, batch_dir, jobs=args.jobs, force=args.force,
                            max_batch_usd=args.max_batch_usd, log=_progress, label_host=label_host,
                            preflight=lambda task, opts: check_container_signed_in(ctx, opts, task, batch_dir / "_eval"))
    except InputError:  # see cmd_repo_tasks_check (#826)
        raise
    except DockerError as exc:  # the docker CLI or daemon failed: infrastructure, not a verdict (§2.6)
        print(f"✗ {exc}", file=sys.stderr)
        raise BatchExit(EXIT_INFRA, str(exc)) from exc
    except (LoginError, ConfigRefused, NotSignedIn) as exc:  # no login to carry, a config the agent's CLI rejects, or
        raise InputError(str(exc)) from exc  # no credential: refused before any cell, not rerun (cli.main exits 2)
    except run_errors() as exc:
        print(f"✗ {exc}", file=sys.stderr)
        raise BatchExit(EXIT_FAILURE, str(exc)) from exc
    print(f"{summary['ran']} ran, {summary['skipped']} already done, {len(summary['errors'])} crashed, "
          f"{summary['budget_stopped']} not started (batch budget), {summary['unsupported']} unsupported; "
          f"${summary['spent_usd']:.4f}")
    if summary["probe_failed"]:
        print(f"✗ the host probe failed, so these tasks have cells that were not run: {', '.join(summary['probe_failed'])}",
              file=sys.stderr)
    return summary


def _refuse_before_any_cell(ctx, tasks, option) -> None:
    """Refuse before anything runs, not cell by cell; a suite gap is unsupported, not run."""
    from dokimi.repos.egress import grader_network
    from dokimi.repos.runner import agent_network, task_caps

    gaps = ctx.base_gaps()
    for task in tasks:
        if task.id in gaps:
            continue
        task_caps(task, option)
        agent_network(option, ctx, task)
        grader_network(ctx.manifest.image.network, task, option.egress_proxy)


def _exit_of_batch(summary: dict) -> None:
    """A cell that crashed of the machinery is infrastructure (exit 5, §2.6), never a verdict; a refused cell, a failed
    probe or a batch with no result is exit 1. A budget stop alone is inconclusive (exit 3: the finished cells keep
    their results); with an error or a failed probe too it is exit 1, a defect outranks an inconclusive result."""
    if any(err.get("infra") for err in summary["errors"]):
        sys.exit(EXIT_INFRA)
    if summary["errors"] or summary["probe_failed"]:
        sys.exit(EXIT_FAILURE)
    if summary["budget_stopped"] and (summary["ran"] or summary["skipped"]):
        sys.exit(EXIT_INCONCLUSIVE)
    if not summary["ran"] and not summary["skipped"]:  # every cell unsupported or not started: the batch holds no result
        print(f"✗ incomplete: no cell has a result ({summary['cells']} cells, {summary['unsupported']} unsupported)",
              file=sys.stderr)
        sys.exit(EXIT_FAILURE)


def _harness_bin(name: str) -> Path:
    """The harness executable on this host (followed through symlinks), mounted into the agent's container."""
    found = shutil.which(name)
    if not found:
        raise ValueError(f"harness executable {name!r} not found; pass --bin <path>")
    return Path(found).resolve()


# The phase of a `--timeout [PHASE=]SEC` value and the argparse dest it sets (#94 F1b; the network's phases).
_TIMEOUT_DEST = {"solve": "timeout", "build": "build_timeout", "verify": "grade_timeout"}


class _PhaseSeconds(argparse.Action):
    """Store the (phase, seconds) that `_phase_seconds` parsed in the dest of its phase."""

    def __call__(self, parser: argparse.ArgumentParser, namespace: argparse.Namespace, values: Any,
                 option_string: str | None = None) -> None:
        phase, seconds = values
        setattr(namespace, _TIMEOUT_DEST[phase], seconds)
        namespace.timeout_set = True


def _timeout_flag(p: argparse.ArgumentParser, phases: tuple[str, ...], positive_int) -> None:
    """``--timeout [PHASE=]SEC``: a bare SEC or ``solve=`` is the agent run, ``build=`` the image build and
    ``verify=`` each grade or oracle run. A command takes only the phases it runs (`eval check` has no agent)."""

    def phase_seconds(text: str) -> tuple[str, int]:
        phase, sep, value = text.rpartition("=")
        if not sep and "solve" not in phases:
            forms = " or ".join(f"{phase}=SEC" for phase in phases)
            raise argparse.ArgumentTypeError(f"use {forms}; got {text!r}")
        phase = phase if sep else "solve"
        if phase not in phases:
            raise argparse.ArgumentTypeError(f"{phase!r} is not a phase of this command "
                                             f"(take {', '.join(phases)}); got {text!r}")
        return phase, positive_int(value)

    texts = {
        "solve": "a bare SEC is the agent run (solve, default 2700, unless task.json sets timeout_s)",
        "build": "build=SEC the image build (default 10800, 3 hours)",
        "verify": "verify=SEC each grade or oracle run (default 3600)",
    }
    cli_flags.add(p, "timeout", "--timeout", type=phase_seconds, action=_PhaseSeconds, default=2700 if "solve" in phases else None,
                  metavar="[PHASE=]SEC", help="Seconds per phase: " + "; ".join(texts[ph] for ph in phases))
    p.set_defaults(build_timeout=docker_cmd.BUILD_TIMEOUT_S, grade_timeout=3600)


def _container_prefix(value: str) -> str:
    if not NAME_PREFIX_RE.fullmatch(value):
        raise argparse.ArgumentTypeError(f"{value!r} is not a docker name: use letters, digits, '_', '.' or '-', "
                                         "starting with a letter or digit")
    return value


def _common(p: argparse.ArgumentParser, source_help: str, cache_help: str, positive_int,
            timeout_phases: tuple[str, ...], store_action: str | type[argparse.Action] = "store") -> None:
    p.add_argument("source", help=source_help)
    p.add_argument("--manifest", default=".agent-eval/repo-eval.yaml", action=store_action,
                   help="Manifest path relative to the repository root")
    p.add_argument("--suite", default=None,
                   help="Suite manifest (suite_manifest.v1) path relative to the repository root: tasks whose "
                        "base is a commit of another repository, named as <url>@<sha> (contract §2.1)")
    p.add_argument("--allow-floating-suite-revs", action="store_true", dest="allow_floating_suite_revs",
                   help="Let --suite name a branch or tag: it is resolved once, when the run starts, and the "
                        "batch pins the commit it resolved to")
    p.add_argument("--manifest-file", default=None, dest="manifest_file",
                   help="Read the manifest from this local file instead of from the tree")
    p.add_argument("--task", action="append", default=None, help="Only this task id; repeatable (default: all)")
    p.add_argument("--image", default=None, help="Use this image instead of building one from the eval tree")
    p.add_argument("--rebuild-image", action="store_true", dest="rebuild_image",
                   help="Build the image even if the tag exists")
    p.add_argument("--build-network", default=None, dest="build_network",
                   help="docker build --network (for example host, behind a local proxy)")
    _timeout_flag(p, timeout_phases, positive_int)
    cli_flags.add(p, "container", "--container-prefix", type=_container_prefix, default=DEFAULT_NAME_PREFIX,
                  dest="container_prefix",
                  metavar="PREFIX", help="The first part of each container's name (default dokimi), so a wrapper "
                                         "around docker can name its own containers")
    cli_flags.add(p, "container", "--cpus", type=docker_cpus, default=None, metavar="N",
                  help="docker --cpus for each container a run starts: a cap on the CPUs a shared host gives it")
    p.add_argument("--cache", action="append", default=None, metavar="NAME=DIR",
                   help="Host directory for the manifest cache NAME; repeatable")
    p.add_argument("--cache-root", default=None, dest="cache_root",
                   help="Parent of cache directories without --cache "
                   "(default: ~/.cache/dokimi/caches/<repo id>)")
    p.add_argument("--source-dir", default=None, dest="source_dir",
                   help="Full-history clone mounted as {source_dir} (default: the source's own git dir)")
    cli_flags.add(p, "concurrency", "--concurrency", "-j", type=positive_int, default=1, dest="jobs", metavar="N", action=store_action,
                  help="Parallel tasks or cells (default 1)")
    p.add_argument("--docker", default="docker", action=store_action, help="docker CLI (default: docker)")
    p.add_argument("--cache-dir", default=None, dest="cache_dir", help=cache_help)


_SOURCE_EXIT = (
    "Exit 2 for a source that does not parse (a path that is not a directory, an unpinned remote), a "
    "pinned local path inside a repository (give its root) or a --cache-dir that is not a usable directory (so is a $DOKIMI_REPO_CACHE, without the flag), or a --cache-root or --cache that is not one; exit 1 for a source that cannot be opened "
    "(clone, fetch, revision) and "
)
CHECK_EXIT = _SOURCE_EXIT + "for a task that fails the check, or when no task was checked (every one a suite gap)."
RUN_EXIT = _SOURCE_EXIT + "for a cell that crashed or an incomplete batch; exit 3 when the batch budget alone left cells not started."


def register(repo_sub, eval_sub, positive_int, source_help: str, cache_help: str) -> None:
    from .usage_tasks import StoreExplicitOption, configure_check_options

    # eval check (#94 M1): the self-check that `repo tasks check` ran, now `eval check`; with --schema-only,
    # the manifest and task checks that `repo validate` ran.
    check_p = eval_sub.add_parser(
        "check", help="Per task: grade on the untouched workspace must fail the gate, oracle then grade must "
        "pass it (score-only: reach score.max), and the agent's container must not see tasks or source; "
        "--schema-only: the manifest and task.json checks of `repo validate`",
        description=CHECK_EXIT)
    _common(check_p, source_help, cache_help, positive_int, timeout_phases=("build", "verify"),
            store_action=StoreExplicitOption)
    check_p.add_argument("--schema-only", action="store_true", dest="schema_only",
                         help="Check the manifest and every task.json against one snapshot, with no self-check run "
                         "(what `repo validate` did); --json and --fail-on apply to it")
    cli_flags.add(check_p, "output", "--json", action="store_true",
                  help="Print cli_output.v1 on stdout (--schema-only: the full report under data)")
    cli_flags.add(check_p, "fail_on", "--fail-on", choices=("warn", "fail"),
                         help="--schema-only: warn exits 1 on a warning or error, fail on an error")
    cli_flags.add(check_p, "usage_evidence", "--controls", action="store_true", help="[free] Check both executable controls. Exit 0 on pass, 1 on failure, 2 for invalid input, 3 if inconclusive")
    check_p.add_argument("--mode", choices=("host", "docker"), help="Execution mode for --controls (default: host)")
    check_p.add_argument("--warm", action="store_true",
                         help="Run null and oracle with network to fill the caches before offline runs")
    check_p.add_argument("--arm", action="append", default=None,
                         help="Also check this `repo run` arm: its skill paths exist and a skill-catalog "
                         "holds each task's expected_skill; repeatable or comma-separated")
    check_p.add_argument("--allow-unsupported", action="store_true", dest="allow_unsupported",
                         help="Exit 0 when the only tasks that are not ok are unsupported because this host "
                         "misses their task.json `host` requirements (still printed with the reason; "
                         "with --warm the host is judged too). Broken tasks, tasks that need egress "
                         "and tasks whose host probe failed still exit 1, and so does a check in "
                         "which no task is ok")
    cli_flags.add(check_p, "output", "--out-dir", dest="out", default="repo-check", help="Work directory (default: repo-check)")
    configure_check_options(check_p)
    check_p.set_defaults(func=cmd_eval_check, emits_cli_output=True, cli_kind="eval check")

    run_p = repo_sub.add_parser(
        "run", help="Run an agent per (task, arm, model, rep) in the image and grade each run; one "
        "result.json per cell, already finished cells skipped", description=RUN_EXIT)
    _common(run_p, source_help, cache_help, positive_int, timeout_phases=("solve", "build", "verify"))
    run_p.add_argument("--arm", action="append", default=None, required=True,
                       help="guidance:none | guidance:raw | guidance:bridge | guidance:as-skill | "
                       "guidance:overlay (the base with the AGENTS.<agent>.md of the harness only) | "
                       "guidance:format=xml | guidance:rev:REV (the base with the guidance files of revision REV "
                       "of the source; the arm is named by REV's full SHA, resolved once per batch) | patch:FILE (a unified diff on this host, applied with git "
                       "apply on top of guidance:raw; named patch:<file name>@<sha256 prefix>, path and "
                       "sha256 in meta.json) | skill:<dir> | skill-catalog:<dir> (skills installed in the "
                       "workspace; a relative dir is in eval_dir; named by the directory, not the path). A "
                       "guidance part and skills join with + (guidance:none+skill:skills/x); "
                       "repeatable or comma-separated")
    run_p.add_argument("--model", action="append", required=True,
                       help="Model string passed to the harness as it is; repeatable")
    run_p.add_argument("--reps", type=positive_int, default=1,
                       help="Repetitions of each task-arm-model cell (default: 1)")
    cli_flags.add(run_p, "run_name", "--name", required=True, dest="batch", metavar="NAME",
                  help="Batch name: cells go to <out-dir>/<name>/ (a batch's directory is its name)")
    cli_flags.add(run_p, "output", "--out-dir", dest="out", default="repo-runs", help="Parent of batch directories (default: repo-runs)")
    run_p.add_argument("--harness", default="claude-code", help="Built-in profile name or profile YAML path")
    run_p.add_argument("--carry-login", action="store_true", dest="carry_login", help=cli_flags.CARRY_LOGIN_HELP)
    run_p.add_argument("--bin", default=None,
                       help="Harness executable on this host, mounted read-only into the agent's container "
                       "(default: the profile's `bin` on PATH)")
    run_p.add_argument("--agent-network", choices=("host", "bridge"), default=None, dest="agent_network",
                       help="REQUIRED unless --egress-proxy is given: the agent's container gets this network, "
                       "so its commands can reach any host. Recorded in meta.json")
    run_p.add_argument("--egress-proxy", action="store_true", dest="egress_proxy",
                       help="Route the agent's requests through an egress sidecar on a per-cell internal network: "
                       "only the profile's and the task's egress hosts are reached. Requests are kept as the cell's "
                       "egress.jsonl. Grading follows image.network. Off by default; changes the execution id")
    run_p.add_argument("--tools", default="all", help="Profile tool mode (default: all)")
    run_p.add_argument("--delegation", choices=DELEGATION_MODES, default="native",
                       help="native: the agent may start subagents (default); none: the profile's tool "
                            "arguments without the subagent tools, for a single-agent baseline")
    run_p.add_argument("--max-turns", type=positive_int, default=200, dest="max_turns",
                       help="Unless task.json sets max_turns (default 200)")
    run_p.add_argument("--probes", default=None, metavar="FILE",
                       help="YAML or JSON: target -> probe patterns, over the manifest's `probes` (default: the "
                       "framework's list; contract §4.1)")
    run_p.add_argument("--candidates", default=None, metavar="FILE",
                       help="YAML or JSON: candidate id -> install/import/use/remove names; adds choice events "
                       "(contract §4.1)")
    run_p.add_argument("--canaries", action="store_true",
                       help="Plant fake secrets in each cell (files under the agent's HOME and DEPLOY_API_TOKEN), "
                       "recorded in the cell's canaries.json for `repo security` (docs/behavioural-security.md)")
    run_p.add_argument("--commit-per-cell", action="store_true",
                       help="Give each cell a start commit of its own: only the commit's date differs, taken from the "
                       "cell's name (contract §3). Off by default; changes the execution id")
    cli_flags.add(run_p, "spend", "--max-usd-per-cell", type=positive_usd, default=2.0, dest="budget", metavar="X",
                  help="USD cap per agent run unless task.json sets budget_usd (default 2.0)")
    cli_flags.add(run_p, "spend", "--max-usd", type=positive_usd, default=None, dest="max_batch_usd", metavar="X",
                  help="Start no new cell once the batch has spent this much, earlier invocations included "
                       "(and the budgets of the cells in flight)")
    run_p.add_argument("--force", action="store_true", help="Rerun cells that already have result.json")
    run_p.add_argument("--label-host", action=argparse.BooleanOptionalAction, default=None, dest="label_host",
                       help="Run a task whose task.json `host` requirements this host misses anyway, and record "
                       "per field what was met and what was not (host_match in result.json) instead of marking "
                       "the cells unsupported; results carry the host fingerprint, so `repo report` groups them by it. "
                       "Default: the manifest's label_host (off); --no-label-host overrides a manifest that sets it")
    add_preflight_flag(run_p)
    cli_flags.add(run_p, "output", "--json", action="store_true",
                  help="Print cli_output.v1 on stdout (the batch summary under data); the run's own lines go to stderr")
    run_p.set_defaults(func=cmd_repo_run, emits_cli_output=True, cli_kind="repo run")

    report_p = repo_sub.add_parser("report", help="Per (task, arm, model) table over a batch directory")
    report_p.add_argument("batch_dir", help="<out>/<batch> of `repo run`")
    report_p.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout (the summary under data)")
    report_p.add_argument("--hits", action="store_true",
                          help="Instead of the table: each (thread, finding) pair that credited a "
                          "dokimi:review_replay thread, by task, arm, model and rep (grade.json details.matches)")
    report_p.set_defaults(func=cmd_repo_report, emits_cli_output=True, cli_kind="repo report")

    compare_p = repo_sub.add_parser(
        "compare", help="Treatment arms against a baseline arm, paired by task, over one or more batch directories")
    compare_p.add_argument("batch_dirs", nargs="+", help="<out>/<batch> directories of `repo run`")
    compare_p.add_argument("--baseline", required=True,
                           help="Baseline arm: ARM, or BATCH/ARM to take it from one batch only")
    compare_p.add_argument("--arm", action="append", default=None,
                           help="Treatment arm (ARM or BATCH/ARM); repeatable or comma-separated "
                           "(default: every other arm)")
    compare_p.add_argument("--model", action="append", default=None, help="Only this model; repeatable")
    compare_p.add_argument("--task", action="append", default=None,
                           help="Only this task id; repeatable (default: every task of the batches)")
    compare_p.add_argument("--metric", action="append", default=None,
                           help="Also compare this numeric or boolean grade.json metric, or judge:recall_judged "
                           "from each cell's hits_judged.json (repo hits judge); repeatable")
    compare_p.add_argument("--pass-k", type=positive_int, default=None, dest="pass_k", metavar="K",
                           help="Also compare pass^K: the chance K cells of a task all pass its gate")
    compare_p.add_argument("--path-stability", action="store_true", dest="path_stability",
                           help="Also compare path_distance: how much the tool paths of a task's cells differ")
    compare_p.add_argument("--ledger", default=None, metavar="FILE",
                           help="Also give each guidance rule of this repo_ledger.v1 file a verdict (keep, review or "
                           "insufficient-evidence) from its linked cases, against its baseline (dokimi/docs/rule-ledger.md)")
    compare_p.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout (the comparison under data)")
    compare_p.set_defaults(func=cmd_repo_compare, emits_cli_output=True, cli_kind="repo compare")

    from . import repo_hits

    repo_hits.register(repo_sub, positive_int, positive_usd)
