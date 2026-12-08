# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Entry points in the image, ``grade.json`` (``repo_grade.v1``) and the gate (contract §3, §4.2).

``grade`` and ``oracle`` run in a container of their own after any agent has
exited. It mounts the run directory read-write at ``/eval/run``, the exported
eval dir read-only at ``/eval/content`` and, only for a template that names
``{source_dir}``, the full-history source read-only at ``/eval/source``. A task
whose ``grader`` is ``dokimi:<name>`` runs a built-in grader
(:mod:`dokimi.repos.graders`, mounted read-only at ``/eval/graders``) in that
container instead of the manifest's entry point (contract §4.5). Before
``dokimi:hidden_tests`` grades, the framework copies the task's hidden files into
the workspace and runs ``entry_points.test`` on them in such a container.

A grader failure is a failure of the run on every gated metric: ``grade``
exiting non-zero, timing out, writing no valid ``grade.json``, or writing
``pass: null`` with errors. Excluding such runs would favour arms that break
workspaces.
"""

from __future__ import annotations

import contextlib
import json
import os
import posixpath
import re
import shlex
import shutil
import stat
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Callable

from dokimi import process
from dokimi.artifacts import schema_errors
from dokimi.context.prefilter import command_words
from dokimi.measure import SCORE_BOUND, as_float, is_finite

from .container import (
    CONTENT_DIR,
    GRADERS_DIR,
    INFRA_EXIT,
    RUN_DIR,
    SOURCE_DIR,
    WORKSPACE,
    ContainerError,
    ContainerResult,
    ContainerRunner,
    ContainerSession,
    ContainerSpec,
    DockerError,
    Mount,
)
from .graders import ENTRY as BUILTIN_ENTRY
from .restore import restored
from .graders import HOST_DIR as GRADERS_HOST
from .graders import NAMES as BUILTIN_NAMES
from .graders import PREFIX as BUILTIN_PREFIX
from .graders import builtin_name
from .graders.hidden_tests import HIDDEN_DIR, hidden_files, hidden_source
from .graders.hidden_tests import REPORT as HIDDEN_REPORT
from .graders.hidden_tests import RUN_RECORD as HIDDEN_RECORD
from .graders.command import GROUPS as COMMAND_GROUPS
from .graders.command import LOG_DIR as COMMAND_LOG_DIR
from .graders.command import reference_patches as command_reference_patches
from .graders.command import RECORD as COMMAND_RECORD
from .graders.command import TIMED_OUT as COMMAND_TIMED_OUT
from .graders.command import steps as command_steps
from .graders.command import hidden_problems as command_hidden_problems
from .graders.mutation import LOG_DIR as MUTATION_LOG_DIR
from .graders.mutation import RECORD as MUTATION_RECORD
from .graders.mutation import count_tests as mutation_count_tests
from .graders.mutation import is_build_file as mutation_is_build_file
from .graders.mutation import is_test_file as mutation_is_test_file
from .graders.mutation import packages as mutation_packages
from .graders.mutation import targets_of as mutation_targets_of
from .graders.mutation import task_problems as mutation_task_problems
from .graders.mutation import why_not_run as mutation_why_not_run
from .graders.hidden_tests import task_problems as hidden_task_problems
from .manifest import RepoManifest
from .mutation_workspace import linked, overlay_authored, read_start_sha
from .source import isolated_git_env
from .shell_words import literal_shell_script
from .workspace import Task, checkout_tree

GRADE_SCHEMA = "repo_grade.v1"
_PLACEHOLDER_RE = re.compile(r"\{([a-z_]+)\}")
CONTAINER_PATHS = {"run_dir": RUN_DIR, "eval_dir": CONTENT_DIR, "source_dir": SOURCE_DIR}
GRADE_HOME = "grade-home"  # under {run_dir}, which the agent's container never mounts
MUTATION_BAZEL = ["bazel"]  # the command the mutation targets run with: the image's bazel on PATH
IDLE_ARGV = ["sleep", "infinity"]  # what a grading container with steps runs: nothing, the steps are docker exec calls
STEP_TIMEOUT = "timeout"  # coreutils, in the image: a step ends at its own limit, then gets KILL
STEP_KILL_S = 10          # timeout -k: KILL this long after the TERM of a step that ignores it
STEP_BACKSTOP_S = 60      # the host waits this long past a step's limit, then gives the step up as timed out
AGENT_GIT = "agent-git"    # where the workspace's own .git/config and hooks are moved before grading
# Command-line git configuration outranks .git/config: an fsmonitor or hook the agent set never runs.
_GRADER_GIT_CONFIG = (("core.fsmonitor", "false"), ("core.hooksPath", "/dev/null"))
_PLAIN_GIT_CONFIG = "[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n\tbare = false\n"
# Run-dir files the framework reads or writes after a grader had the run dir read-write.
HOST_FILES = ("meta.json", "task.json", "answer.txt", "events.jsonl", "run_context.json", "result.json",
              "grade.log", "grade.err")
_NOT_FOUND_EXIT = 127  # docker run: the command (here the image's python3) is not on PATH
_PYTHON3_NOT_FOUND_SIG = "exec python3 failed"  # tini's message under --init, which every container runs with


if TYPE_CHECKING:
    from .suite import SuiteBases


@dataclass
class EvalContext:
    """What every container of one evaluation needs: the trees, the image and the caches."""

    manifest: RepoManifest
    git_dir: Path              # full-history git dir task bases are checked out from
    content_dir: Path          # host side of {eval_dir}
    image: str
    runner: ContainerRunner
    caches: dict[str, Path] = field(default_factory=dict)  # cache name -> host directory
    source_dir: Path | None = None  # host side of {source_dir}
    entry_timeout_s: float = 3600
    suite: SuiteBases | None = None  # base checkouts of a suite run (suite.py); None: every base is in git_dir

    def git_dir_for(self, task_id: str) -> Path:
        """The git dir a task's base is checked out from: its suite repository, else ``git_dir``."""
        return self.suite.git_dirs.get(task_id, self.git_dir) if self.suite else self.git_dir

    def base_dirs(self) -> dict[str, Path | None]:
        """The git dir of each suite task's base, None for a task whose repository is missing."""
        return {**dict.fromkeys(self.suite.gaps), **self.suite.git_dirs} if self.suite else {}

    def base_gaps(self) -> dict[str, str]:
        """Why each suite task has no base checkout; its cells are unsupported, not run."""
        return dict(self.suite.gaps) if self.suite else {}

    def cache_mounts(self) -> list[Mount]:
        image = self.manifest.image
        return [Mount(self.caches[c.name], c.path) for c in (image.caches if image else ())]

    def base_env(self, task: Task) -> dict[str, str]:
        """HOME, USER and ``image.env``, the same in the agent's and the graders' containers."""
        env = {"HOME": f"{RUN_DIR}/home", "USER": "eval"}
        values = {**CONTAINER_PATHS, "task": task.id}
        for name, value in (self.manifest.image.env if self.manifest.image else {}).items():
            env[name] = substitute(value, values)
        return env

    def grade_env(self, task: Task) -> dict[str, str]:
        """:meth:`base_env` with a ``HOME`` the agent never had, no user site-packages and git
        configuration that disables what the agent could have set to run code in the grader."""
        env = {**self.base_env(task), "HOME": f"{RUN_DIR}/{GRADE_HOME}", "PYTHONNOUSERSITE": "1"}
        env["GIT_CONFIG_COUNT"] = str(len(_GRADER_GIT_CONFIG))
        for i, (key, value) in enumerate(_GRADER_GIT_CONFIG):
            env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"] = key, value
        return env


def substitute(template: str, values: dict[str, str]) -> str:
    """Replace known ``{placeholders}`` in one pass; a substituted value is never substituted again."""
    return _PLACEHOLDER_RE.sub(lambda m: values.get(m.group(1), m.group(0)), template)


def render_entry(template: str, task: Task) -> list[str]:
    """An entry point as argv: split like a shell would, then substitute each word. No shell runs it."""
    return [substitute(word, {**CONTAINER_PATHS, "task": task.id}) for word in shlex.split(template)]


def _python3_not_found_in_stderr(run_dir: Path, kind: str) -> bool:
    """Whether stderr indicates python3 exec failed (not just any 127 exit).

    Exit 127 can mean other things; only treat it as \"python3 missing\" if stderr
    contains the known exec failure signature."""
    err_file = run_dir / f"{kind}.err"
    if not err_file.exists():
        return False
    try:
        return _PYTHON3_NOT_FOUND_SIG in err_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def run_entry(ctx: EvalContext, kind: str, task: Task, run_dir: Path, network: str,
              name: str | None = None) -> ContainerResult:
    """Run entry point ``kind`` (grade, oracle) for the run in ``run_dir``; logs go to ``<kind>.log``.

    A task whose ``grader`` is ``dokimi:<name>`` runs the framework's built-in grader instead of the
    manifest's entry point, in the same container (contract §4.5)."""
    builtin = builtin_name(task.raw.get("grader"))
    if builtin == "mutation" and (run_dir / "workspace").is_symlink():
        raise ContainerError("mutation workspace is a symbolic link")
    ran: list[ContainerResult] = []  # the grade, for a restore failure after it
    with ExitStack() as stack:
        stack.push(lambda _type, exc, _tb: _grade_failed_first(ran, exc))
        argv, extra = (_builtin_entry(ctx, kind, task, builtin, stack) if builtin is not None
                       else _repo_entry(ctx, kind, task))
        home = run_dir / GRADE_HOME
        shutil.rmtree(home, ignore_errors=True)
        home.mkdir()
        _set_git_config_aside(run_dir, include_info=builtin == "mutation")
        if kind == "grade":
            (run_dir / "grade.json").unlink(missing_ok=True)  # never read a previous grade as this one
        for log in (f"{kind}.log", f"{kind}.err"):  # an earlier entry point's link would be opened for writing
            (run_dir / log).unlink(missing_ok=True)
        mounts = [Mount(run_dir.resolve(), RUN_DIR), Mount(ctx.content_dir.resolve(), CONTENT_DIR, read_only=True)]
        if builtin == "hidden_tests" and kind == "grade":
            _run_hidden_tests(ctx, task, run_dir, network, mounts, name)
        if builtin == "command" and kind == "grade":
            stack.enter_context(_run_commands(ctx, task, run_dir, network, mounts, name))
        if builtin == "mutation" and kind == "grade":
            _run_mutation(ctx, task, run_dir, network, name)
        if builtin == "command" and kind == "oracle":
            _apply_reference(task, run_dir)
        spec = ContainerSpec(image=ctx.image, argv=argv, workdir=WORKSPACE, mounts=mounts + extra + ctx.cache_mounts(),
                             env=ctx.grade_env(task), network=network, name=name, survives_halt=kind == "grade")
        ran.append(result := ctx.runner.run(spec, stdout=run_dir / f"{kind}.log", stderr=run_dir / f"{kind}.err",
                                            timeout_s=ctx.entry_timeout_s))
    if builtin is not None and result.returncode == _NOT_FOUND_EXIT and _python3_not_found_in_stderr(run_dir, kind):
        raise ContainerError(f"{task.raw['grader']} runs on the image's python3, and the image has none on PATH "
                             f"(`{kind}` exited {_NOT_FOUND_EXIT}; see {run_dir / f'{kind}.err'})")
    return result


def _grade_failed_first(ran: list[ContainerResult], exc: BaseException | None) -> None:
    if isinstance(exc, ContainerError) and ran and not ran[0].ok:  # contract: the grading error comes first
        failure = ContainerError(_run_reasons(ran[0], None)[0])
        failure.add_note(str(exc))
        raise failure from exc


def _repo_entry(ctx: EvalContext, kind: str, task: Task) -> tuple[list[str], list[Mount]]:
    """argv of the manifest's entry point ``kind``, and ``{source_dir}`` when it names it."""
    template = ctx.manifest.entry_points.get(kind)
    if not template:
        raise ContainerError(f"the manifest declares no `{kind}` entry point")
    if "{source_dir}" not in template:
        return render_entry(template, task), []
    if ctx.source_dir is None:
        raise ContainerError(f"`{kind}` uses {{source_dir}} but no full-history source is available")
    return render_entry(template, task), [Mount(ctx.source_dir.resolve(), SOURCE_DIR, read_only=True)]


def _builtin_entry(ctx: EvalContext, kind: str, task: Task, builtin: str,
                   stack: ExitStack) -> tuple[list[str], list[Mount]]:
    """argv of built-in grader ``builtin`` for ``kind``, and the read-only mount of its code.

    ``-I``: no ``PYTHONPATH`` from ``image.env``, no user site and no script directory on ``sys.path``,
    so nothing the agent wrote can stand in for a standard-library module."""
    if builtin not in BUILTIN_NAMES:
        raise ContainerError(f"unknown built-in grader {task.raw['grader']!r}; known: "
                             + ", ".join(BUILTIN_PREFIX + n for n in BUILTIN_NAMES))
    try:
        rel = task.dir.resolve().relative_to(ctx.content_dir.resolve())
    except ValueError:
        raise ContainerError(f"task {task.id}: its directory {task.dir} is not in the exported eval dir") from None
    argv = ["python3", "-I", "-B", f"{GRADERS_DIR}/{BUILTIN_ENTRY}", kind, builtin,
            f"{CONTENT_DIR}/{rel.as_posix()}", RUN_DIR]
    # The Docker daemon may see the exported content's parent but not the client's site-packages.
    staging = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="graders-", dir=ctx.content_dir.resolve().parent)))
    graders = shutil.copytree(GRADERS_HOST, staging / "graders", ignore=shutil.ignore_patterns("__pycache__"))
    # The package may have been installed with permissions that other UIDs cannot read.
    graders.chmod(0o755)
    for path in graders.rglob("*"):
        path.chmod(0o755 if path.is_dir() else 0o644)
    staging.chmod(0o711)
    return argv, [Mount(graders, GRADERS_DIR, read_only=True)]


def _run_hidden_tests(ctx: EvalContext, task: Task, run_dir: Path, network: str, mounts: list[Mount],
                      name: str | None) -> None:
    """For ``dokimi:hidden_tests``: copy the task's hidden files into the workspace, run ``entry_points.test`` on
    its hidden tests, and record the exit in the run dir for the grader (contract §4.5)."""
    template = ctx.manifest.entry_points.get("test")
    if not template:
        raise ContainerError("the manifest declares no `test` entry point, which dokimi:hidden_tests runs")
    for entry in (HIDDEN_REPORT, HIDDEN_RECORD, "test.log", "test.err"):  # a stale report is never read
        _clear(run_dir / entry)
    with _staged_hidden(task, run_dir / "workspace") as problem:
        record: dict[str, Any] = {"problem": problem}
        if problem is None:
            tests = [posixpath.normpath(p) for p in task.raw["hidden_tests"]]
            values = {**CONTAINER_PATHS, "task": task.id, "out": f"{RUN_DIR}/{HIDDEN_REPORT}", "tests": " ".join(tests)}
            argv = [w for word in shlex.split(template) for w in (tests if word == "{tests}" else [substitute(word, values)])]
            spec = ContainerSpec(image=ctx.image, argv=argv, workdir=WORKSPACE, mounts=mounts + ctx.cache_mounts(),
                                 env=ctx.grade_env(task), network=network, name=name and f"{name}-test",
                                 survives_halt=True)
            run = ctx.runner.run(spec, stdout=run_dir / "test.log", stderr=run_dir / "test.err",
                                 timeout_s=ctx.entry_timeout_s)
            record = {"rc": run.returncode, "timed_out": run.timed_out, "wall_s": run.wall_s}
    _clear(run_dir / HIDDEN_RECORD)  # the test command ran the subject's code with the run dir writable
    fd = os.open(run_dir / HIDDEN_RECORD, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def _clear(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def _executable_names(script: str) -> Iterator[str]:
    pending = [script]
    while pending:
        for argv in command_words(pending.pop()):
            if argv:
                name = posixpath.basename(argv[0])
                yield name
                if (inner := literal_shell_script(name, argv[1:])) is not None:
                    pending.append(inner)


def _forbidden_run(run_dir: Path, words: list[str]) -> bool:
    """Check literal executable basenames in command events that were not denied."""
    path = run_dir / "events.jsonl"
    if not path.is_file():
        raise ContainerError("no events.jsonl: the agent's commands cannot be checked for forbid_commands")
    banned = set(words)
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if (isinstance(event, dict) and event.get("kind") == "command" and not event.get("denied")
                and isinstance(event.get("text"), str)):
            if any(name in banned for name in _executable_names(event["text"])):
                return True
    return False


@contextlib.contextmanager
def _run_commands(ctx: EvalContext, task: Task, run_dir: Path, network: str, mounts: list[Mount],
                  name: str | None) -> Iterator[None]:
    """For ``dokimi:command``: copy the hidden files into the workspace, run every argv of ``commands``, then
    ``regression`` and ``cleanup`` in one grading container, and record every exit in the run dir for the grader
    (``dokimi.repos.graders.command``). Every command runs whatever an earlier one exited with.
    Keep the files staged until the grader has checked the artifact and root cause."""
    for entry in (COMMAND_RECORD, COMMAND_LOG_DIR):  # a stale record or log is never read
        _clear(run_dir / entry)
    with _staged_hidden(task, run_dir / "workspace", command_hidden_problems) as problem:
        record: dict[str, Any] = {"problem": problem, "groups": {group: [] for group in COMMAND_GROUPS}}
        if problem is None and (words := task.raw.get("forbid_commands")):
            try:
                record["forbidden_run"] = _forbidden_run(run_dir, words)
            except ContainerError as exc:
                record["problem"] = str(exc)
        plan = command_steps(task.raw) if record["problem"] is None else []
        if plan:
            with _grading_container(ctx, task, run_dir, network, mounts, name, COMMAND_LOG_DIR) as steps:
                for group, k, _name, argv in plan:  # every command runs, whatever the earlier ones exited with
                    steps(f"{group}-{k}", argv)
            for group, k, step_name, argv in plan:
                r = steps.results[f"{group}-{k}"]
                record["groups"][group].append({"name": step_name, "argv": argv, "rc": r["rc"],
                                                "timed_out": r["timed_out"]})
        _write_record(run_dir / COMMAND_RECORD, record)
        yield


def _write_record(path: Path, record: dict[str, Any]) -> None:
    """The framework's record of what ran: written after the containers, so the subject's code cannot."""
    _clear(path)  # the commands ran the subject's code with the run dir writable
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


@contextlib.contextmanager
def _grading_container(ctx: EvalContext, task: Task, run_dir: Path, network: str, mounts: list[Mount],
                       name: str | None, log_dir: str) -> Iterator[_Steps]:
    """One grading container for the steps of a grade, which the host drives. The container starts idle (its argv
    is :data:`IDLE_ARGV`), and each step is one ``docker exec`` whose exit status the host reads from that call; the
    container is one per grade, so a server a step starts (Bazel) is still there for the next. No file is mounted
    for the steps' results: the agent's code runs in this container with the run dir writable, so the run dir's
    framework files are moved out of it for the steps (:func:`_stashed`) and the step logs are published to
    ``run_dir/log_dir`` only after the container is gone."""
    with tempfile.TemporaryDirectory(prefix="dokimi-steps-") as tmp, _stashed(run_dir):
        logs = Path(tmp) / "logs"
        logs.mkdir()
        with _container_steps(ctx, task, network, mounts, name and f"{name}-{log_dir}", logs, Path(tmp)) as steps:
            yield steps
        _clear(run_dir / log_dir)
        shutil.move(str(logs), str(run_dir / log_dir))


@contextlib.contextmanager
def _container_steps(ctx: EvalContext, task: Task, network: str, mounts: list[Mount], name: str | None,
                     logs: Path, startup_logs: Path) -> Iterator[_Steps]:
    spec = ContainerSpec(image=ctx.image, argv=list(IDLE_ARGV), workdir=WORKSPACE,
                         mounts=mounts + ctx.cache_mounts(), env=ctx.grade_env(task), network=network,
                         name=name, survives_halt=True)
    with ctx.runner.session(spec, stdout=startup_logs / "start.log", stderr=startup_logs / "start.err") as box:
        yield _Steps(box, logs, int(ctx.entry_timeout_s))


class _Steps:
    """The steps of one grading container. A call runs one argv in it, under coreutils ``timeout`` with the step's
    limit, and records the exit status the host got from that ``docker exec``: ``rc`` is ``None`` when the host gave
    the step up, and ``timed_out`` when the step ended at its limit. A step's output goes to the host's logs."""

    def __init__(self, box: ContainerSession, logs: Path, limit_s: int):
        self._box, self._logs, self._limit_s = box, logs, limit_s
        self.results: dict[str, dict[str, Any]] = {}

    def __call__(self, label: str, argv: list[str], *, input: bytes | None = None) -> int | None:
        r = self._box.exec([STEP_TIMEOUT, "-k", str(STEP_KILL_S), str(self._limit_s), *argv],
                           stdout=self._logs / f"{label}.out", stderr=self._logs / f"{label}.err",
                           timeout_s=self._limit_s + STEP_KILL_S + STEP_BACKSTOP_S, input=input)
        rc = r.returncode
        if rc != 0 and not self._box.alive():  # the container is gone: no exit of its steps is a result to grade
            raise DockerError(f"step {label} exited {rc} and its container is no longer running: no result")
        self.results[label] = {"rc": rc, "timed_out": rc is None or rc in COMMAND_TIMED_OUT}
        return rc


@contextlib.contextmanager
def _stashed(run_dir: Path) -> Iterator[None]:
    """The run dir's framework files (:data:`HOST_FILES`) moved out of the run dir while agent code may run, and put
    back after: whatever the agent's code wrote under those names is cleared, and the framework's copy is restored."""
    with tempfile.TemporaryDirectory(prefix="dokimi-stash-") as tmp:
        moved: list[str] = []

        def put_back() -> None:
            for n in moved:
                shutil.move(str(Path(tmp) / n), str(run_dir / n))

        try:
            for n in HOST_FILES:
                if os.path.lexists(run_dir / n):
                    shutil.move(str(run_dir / n), str(Path(tmp) / n))
                    moved.append(n)
        except BaseException:
            put_back()  # the agent's code has not run yet: the files that moved go back, as they were
            raise
        try:
            yield
        finally:
            for n in HOST_FILES:
                _clear(run_dir / n)
            put_back()


def _git_ws(ws: Path, *args: str) -> process.Completed:
    """Read Git data without truncating filenames or treating a failed command as an empty result."""
    env = process.Env.only((), isolated_git_env())
    result = process.git("--no-replace-objects", "--literal-pathspecs", "-c", "core.fsmonitor=false", *args,
                         cwd=ws, timeout=120, env=env)
    if result.returncode != 0:
        raise ContainerError(f"cannot read the mutation workspace with git {args[0]}: {process.git_failure(result)}")
    return result


def _run_mutation(ctx: EvalContext, task: Task, run_dir: Path, network: str, name: str | None) -> None:
    """Grade tests in a disposable checkout of the task-start commit, applying only the agent's test/build changes."""
    _clear(run_dir / MUTATION_RECORD)
    _clear(run_dir / MUTATION_LOG_DIR)
    ws = run_dir / "workspace"
    if ws.is_symlink() or not ws.is_dir() or (ws / ".git").is_symlink() or not (ws / ".git").is_dir():
        raise ContainerError("mutation workspace has no local .git directory")
    base = read_start_sha(run_dir)
    patches = _mutant_patches(task)
    answer_path = run_dir / "answer.txt"
    answer = answer_path.read_text(encoding="utf-8", errors="replace") if answer_path.is_file() else ""
    targets = mutation_targets_of(answer)
    # The trial only receives the authored overlay, so ignored workspace outputs stay out of it.
    untracked = set(_git_ws(ws, "ls-files", "--others", "--exclude-standard", "-z").nul_fields())
    tracked = _git_ws(ws, "diff", "--no-renames", "--no-ext-diff", "--name-only", "-z", base, "--").nul_fields()
    changed = sorted((set(tracked) | untracked) - {""})
    authored = [f for f in changed if mutation_is_test_file(f) or mutation_is_build_file(f)]
    src = sorted(set(changed) - set(authored))
    pkgs = mutation_packages(task.raw)
    package_files = [f for f in authored if any(f.startswith(p + "/") for p in pkgs) and (ws / f).is_file()]
    why = _link_why(ws, changed) or mutation_why_not_run(targets, task.raw, package_files)
    record: dict[str, Any] = {
        "problem": None, "why": why, "targets": targets, "steps": {},
        "authored_files": authored, "src_modified": src,
        "n_tests": sum(mutation_count_tests((ws / f).read_text(encoding="utf-8", errors="replace"))
                       for f in authored if f.endswith((".cpp", ".cc", ".hpp")) and not linked(ws, f)
                       and (ws / f).is_file()),
        "diff_lines": _diff_lines(ws, base, authored, untracked),
        "mutants": [{"name": rel} for rel, _ in patches],
    }
    if why is None and isinstance(targets, list):  # why_not_run: no targets means no list
        test = [*MUTATION_BAZEL, "test", *targets, "--nocache_test_results", "--test_output=errors"]
        with tempfile.TemporaryDirectory(prefix=".mutation-", dir=run_dir.parent) as temp:
            scratch = Path(temp)
            template, logs = scratch / "template", scratch / "logs"
            template.mkdir()
            logs.mkdir()
            checkout_tree(ws / ".git", base, template)
            overlay_authored(ws, template, authored)

            @contextlib.contextmanager
            def trial_steps(label: str) -> Iterator[_Steps]:
                with tempfile.TemporaryDirectory(dir=scratch) as case:
                    case_dir = Path(case)
                    trial, runtime = case_dir / "workspace", case_dir / "run"
                    shutil.copytree(template, trial, symlinks=True)
                    (runtime / GRADE_HOME).mkdir(parents=True)
                    mounts = [Mount(runtime, RUN_DIR), Mount(trial, WORKSPACE)]
                    trial_name = name and f"{name}-mutation-{label}"
                    startup = logs / label
                    startup.mkdir()
                    with _container_steps(ctx, task, network, mounts, trial_name, logs, startup) as steps:
                        yield steps
                    record["steps"].update(steps.results)

            try:
                with trial_steps("baseline") as baseline:
                    passed = baseline("baseline", test) == 0
                if passed:
                    _run_mutants(trial_steps, patches, test)
            finally:
                shutil.move(str(logs), str(run_dir / MUTATION_LOG_DIR))
    _write_record(run_dir / MUTATION_RECORD, record)


def _run_mutants(trial_steps: Callable[[str], contextlib.AbstractContextManager[_Steps]],
                 patches: list[tuple[str, bytes]], test: list[str]) -> None:
    """Use a clean sandbox for each patch. Abort on a failed state transition."""
    for i, (_rel, data) in enumerate(patches):
        with trial_steps(str(i)) as steps:
            check = steps(f"check-{i}", ["git", "apply", "--check", "-"], input=data)
            if check == _NOT_FOUND_EXIT:
                raise ContainerError("the mutation grading image needs git on PATH for applying patches")
            if check != 0:
                break
            if steps(f"apply-{i}", ["git", "apply", "-"], input=data) != 0:
                break
            steps(f"test-{i}", test)
            if steps(f"revert-{i}", ["git", "apply", "-R", "-"], input=data) != 0:
                break


def _mutant_patches(task: Task) -> list[tuple[str, bytes]]:
    problems = mutation_task_problems(task.raw)
    if problems:
        raise ContainerError(f"task {task.id}: {'; '.join(problems)}")
    rels = task.raw.get("mutants") or [p.relative_to(task.dir).as_posix()
                                      for p in sorted((task.dir / "mutants").glob("*.patch"))]
    if not rels:
        raise ContainerError(f"task {task.id}: no mutant patch files")
    patches = []
    for path in rels:
        rel = PurePosixPath(path).as_posix()
        if _linked_in_task(task.dir, rel):
            raise ContainerError(f"task {task.id}: mutant patch {rel} is missing or is a symbolic link")
        patches.append((rel, (task.dir / rel).read_bytes()))
    return patches


def _link_why(ws: Path, changed: list[str]) -> str | None:
    """Why the run is refused when a changed path is a symbolic link: restoring or saving it would follow the link out
    of the tree, reading a host file into the workspace."""
    links = [f for f in changed if linked(ws, f)]
    return f"symbolic link in the agent's tree: {links[0]}" if links else None


def _diff_lines(ws: Path, base: str, files: list[str], untracked: set[str]) -> int:
    """Changed lines of ``files`` against ``base``; a new file counts all its lines (``git diff`` ignores it)."""
    n = 0
    tracked = [f for f in files if f not in untracked]
    for line in _git_ws(ws, "diff", "--no-renames", "--no-ext-diff", "--no-textconv", "--numstat", "-z",
                        base, "--", *tracked).nul_fields() if tracked else []:
        parts = line.split("\t")
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            n += int(parts[0]) + int(parts[1])
    for f in files:
        if f in untracked and not linked(ws, f) and (ws / f).is_file():
            n += len((ws / f).read_bytes().splitlines())
    return n


def _apply_reference(task: Task, run_dir: Path) -> None:
    """For ``dokimi:command``'s oracle: apply the task's reference patches to the workspace with git, on the host
    (the grader in the container starts no process). A patch that does not apply stops the oracle."""
    workspace = run_dir / "workspace"
    for rel, flags in command_reference_patches(task.raw):
        patch = task.dir / rel
        if not patch.is_file():
            raise ContainerError(f"task {task.id}: reference patch {rel} is not in the task")
        done = process.run(["git", "-C", str(workspace), "apply", *flags, str(patch)], timeout=120,
                           env=process.Env.only(("PATH",)))
        if done.returncode:
            raise ContainerError(f"task {task.id}: reference patch {rel} does not apply: "
                                 f"{done.stderr.strip()[-500:]}")


def _stage_hidden(task: Task, workspace: Path,
                  problems_of: Callable[[dict[str, Any]], list[str]] = hidden_task_problems, *,
                  staged: list[str]) -> str | None:
    """Copy each hidden file into ``workspace``, replacing what is there; why it cannot, or ``None``. The agent
    has exited, so the tree holds still: a link on the way would write outside it, and is refused."""
    problems = problems_of(task.raw)
    if problems:
        return "; ".join(problems)
    if workspace.is_symlink() or not workspace.is_dir():
        return "the workspace is not a directory"
    for rel in hidden_files(task.raw):
        for parent in reversed(PurePosixPath(rel).parents[:-1]):  # a, a/b: the directories on the way
            d = workspace / parent
            if d.is_symlink() or (d.exists() and not d.is_dir()):
                return f"hidden file {rel}: {parent} in the workspace is a symbolic link or not a directory"
        src = hidden_source(rel, lambda r: _present_in_task(task.dir / HIDDEN_DIR / r))
        if src is None:
            return f"hidden file {rel}: {HIDDEN_DIR}/{rel} in the task does not exist"
        if _linked_in_task(task.dir / HIDDEN_DIR, src):
            return f"hidden file {rel}: {HIDDEN_DIR}/{src} in the task is a symbolic link or not a file"
        dest = workspace / rel
        if dest.exists() and not dest.is_symlink() and not dest.is_file():
            return f"hidden file {rel}: the workspace has a directory there"
        dest.parent.mkdir(parents=True, exist_ok=True)
        staged.append(rel)  # also clean up a copy that failed partway through
        dest.unlink(missing_ok=True)  # a link the agent left there is replaced, not written through
        try:
            shutil.copy(task.dir / HIDDEN_DIR / src, dest)  # with its mode: a 100755 file stays executable
        except OSError as exc:
            return f"hidden file {rel}: {exc}"
    return None


@contextlib.contextmanager
def _staged_hidden(task: Task, workspace: Path,
                   problems_of: Callable[[dict[str, Any]], list[str]] = hidden_task_problems) -> Iterator[str | None]:
    """:func:`_stage_hidden` for the length of a grade; the workspace is then as the agent left it (see
    :func:`restore.restored`), so a regrade of the run never reads the grader's files as the agent's changes."""
    usable = not problems_of(task.raw) and workspace.is_dir() and not workspace.is_symlink()
    rels = list(hidden_files(task.raw)) if usable else []
    with restored(workspace, rels) as staged:
        yield _stage_hidden(task, workspace, problems_of, staged=staged)


def _present_in_task(path: Path) -> bool:
    """A file, or a symbolic link (dangling or not): a link is refused by :func:`_linked_in_task`, not taken for missing."""
    return path.is_file() or path.is_symlink()


def _linked_in_task(hidden: Path, rel: str) -> bool:
    """Whether ``hidden/<rel>`` is no regular file or is reached through a symbolic link: the copy would
    follow it to a host file that is not the task's."""
    on_the_way = [hidden, *(hidden / p for p in reversed(PurePosixPath(rel).parents[:-1])), hidden / rel]
    return any(p.is_symlink() for p in on_the_way) or not (hidden / rel).is_file()


def _set_git_config_aside(run_dir: Path, *, include_info: bool = False) -> None:
    """Move the workspace's ``.git/config``, hooks and other config sources to ``agent-git/`` and
    write a plain config: a filter, diff driver, alias or include the agent set does not run in the
    grader. The first move is kept, so a regrade does not overwrite the agent's original: the moves go to
    a directory renamed to ``agent-git/`` after the last one, and a grade after a crash in between finishes them.
    Mutation grading also sets aside ``info/`` because its attributes can change a checkout of ``start_sha``."""
    dot_git = run_dir / "workspace" / ".git"
    aside = run_dir / AGENT_GIT
    if not aside.exists():
        partial = run_dir / f".{AGENT_GIT}.partial"  # a leading dot: no image.env scratch entry can have the name
        if partial.is_symlink() or not partial.is_dir():
            _clear(partial)
            partial.mkdir()
        for name, path in _git_config_sources(dot_git, include_info):
            _clear(partial / name)
            path.rename(partial / name)  # atomic: workspace/ is in the run dir, on its file system
        partial.rename(aside)
    for _, path in _git_config_sources(dot_git, include_info):  # what a grader wrote since the first move
        _clear(path)
    if dot_git.is_dir() and not dot_git.is_symlink():
        (dot_git / "config").write_text(_PLAIN_GIT_CONFIG, encoding="utf-8", errors="replace")


def _git_config_sources(dot_git: Path, include_info: bool) -> list[tuple[str, Path]]:
    """The workspace's git config sources and their names in ``agent-git/``: a ``.git`` file or link (the
    agent's own repository elsewhere: the grader gets none), else the config, hooks and pointers in ``.git/``."""
    if dot_git.is_symlink() or dot_git.is_file():
        return [("dot-git", dot_git)]
    if not dot_git.is_dir():
        return []
    names = ["config", "config.worktree", "commondir", "hooks"]
    if include_info:
        names.append("info")
    sources = [(name, dot_git / name) for name in names]
    return [(name, path) for name, path in sources if path.exists() or path.is_symlink()]


def check_grade(doc: Any) -> list[str]:
    """Problems with a ``grade.json`` document; empty when it is a valid ``repo_grade.v1``."""
    return schema_errors(GRADE_SCHEMA, doc)


def replaced_files(run_dir: Path) -> list[str]:
    """:data:`HOST_FILES` in ``run_dir`` that are a link, a directory or anything but a regular file:
    the grader runs the agent's code, and the host must not read or write through what it left."""
    out = []
    for name in HOST_FILES:
        try:
            if not stat.S_ISREG(os.lstat(run_dir / name).st_mode):
                out.append(name)
        except FileNotFoundError:
            pass
    return out


def read_grade_json(path: Path) -> tuple[Any, list[str]]:
    """The JSON value of a cell's ``grade.json``, read as the host must: a link, FIFO or other non-regular file
    is not read, and a file nested too deep to parse is no grade. ``(None, problems)`` when it is not one."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None, ["grade.json is not a regular file"]
        # O_NOFOLLOW: a link swapped in after the lstat is not followed either
        with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb") as f:
            return json.loads(f.read().decode("utf-8")), []
    except FileNotFoundError:
        return None, ["no grade.json written"]
    except (OSError, ValueError, RecursionError) as exc:
        return None, [f"grade.json is not JSON: {exc}"]


def read_grade(run_dir: Path) -> tuple[dict[str, Any] | None, list[str]]:
    doc, problems = read_grade_json(run_dir / "grade.json")
    if problems:
        return None, problems
    problems = check_grade(doc)
    return (None, [f"grade.json is not {GRADE_SCHEMA}: {p}" for p in problems]) if problems else (doc, [])


def gate_ok(task: Task, grade: dict[str, Any]) -> bool:
    """Whether a valid grade passes the task's ``gate`` (default ``["pass"]``)."""
    metrics = grade.get("metrics") or {}
    for entry in task.raw.get("gate", ["pass"]):
        if isinstance(entry, dict):
            value = metrics.get(entry["metric"])
            # `not >=`, not `<`: a NaN minimum compares false both ways, and a NaN metric must not pass either
            if not is_finite(value) or not value >= entry["min"]:
                return False
        else:
            value = grade.get("pass") if entry == "pass" else metrics.get(entry)
            if value is not True:
                return False
    return True


def score_value(task: Task, grade: dict[str, Any] | None) -> float | None:
    if not task.score or grade is None:
        return None
    # NaN, inf, a bool or a score past SCORE_BOUND is no measurement: `repo report` refuses such a cell
    return as_float((grade.get("metrics") or {}).get(task.score["metric"]), SCORE_BOUND)


def outcome(task: Task, run_dir: Path, result: ContainerResult, error: str | None = None) -> dict[str, Any]:
    """The framework's verdict on one ``grade`` run (contract §4.2); ``error`` when the run itself failed."""
    grade, problems = read_grade(run_dir)
    reasons = _run_reasons(result, error) + problems
    reasons += [f"{name} is not a regular file after grading" for name in replaced_files(run_dir)]
    reasons += _grade_reasons(task, grade, bool(reasons))
    failed = bool(reasons)
    score_only = not failed and grade is not None and grade["pass"] is None
    return {
        "status": "grader_failure" if failed else "graded",
        "pass": None if grade is None else grade["pass"],
        "success": None if score_only else (False if failed else gate_ok(task, grade or {})),
        "score": None if failed else score_value(task, grade),
        "score_only": score_only,
        "reasons": reasons,
        "rc": result.returncode,
        "timed_out": result.timed_out,
        "wall_s": result.wall_s,
    }


def _run_reasons(result: ContainerResult, error: str | None) -> list[str]:
    if error:
        return [error]
    if result.timed_out:
        return ["grade timed out"]
    return [f"grade exited {result.returncode}"] if result.returncode != 0 else []


def _grade_reasons(task: Task, grade: dict[str, Any] | None, failed: bool) -> list[str]:
    """Why a valid ``grade.json`` still makes a grader failure; ``failed``: the run already is one."""
    if grade is None:
        return []
    if grade["pass"] is None and grade["errors"]:
        return ["grader error: " + str(grade["errors"][0]).strip().splitlines()[0][:300]]
    if grade["pass"] is None and not task.score:
        # score-only is a property of the task, not of one grade: a gated task's grade must decide
        return ["grade.json is score-only (pass: null) but task.json has no `score`"]
    if not failed and task.score and score_value(task, grade) is None:
        # a missing score would leave the mean, while a grader failure counts as 0
        return ["grade.json has no numeric metrics." + task.score["metric"]
                + f" that is finite and within +-{SCORE_BOUND:g} (task.json `score`)"]
    return []


def failed_outcome(reason: str) -> dict[str, Any]:
    """:func:`outcome` for a run that was never graded (the grade could not start, or the host failed
    around it): a grader failure that reads nothing from the run dir."""
    return {"status": "grader_failure", "pass": None, "success": False, "score": None, "score_only": False,
            "reasons": [reason], "rc": INFRA_EXIT, "timed_out": False, "wall_s": 0.0}
