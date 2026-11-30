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

import json
import os
import posixpath
import re
import shlex
import shutil
import stat
import tempfile
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Callable

from dokimi import process
from dokimi.artifacts import schema_errors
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
    ContainerSpec,
    Mount,
)
from .graders import ENTRY as BUILTIN_ENTRY
from .graders import HOST_DIR as GRADERS_HOST
from .graders import NAMES as BUILTIN_NAMES
from .graders import PREFIX as BUILTIN_PREFIX
from .graders import builtin_name
from .graders.hidden_tests import HIDDEN_DIR, hidden_files
from .graders.hidden_tests import REPORT as HIDDEN_REPORT
from .graders.hidden_tests import RUN_RECORD as HIDDEN_RECORD
from .graders.command import GROUPS as COMMAND_GROUPS
from .graders.command import LOG_DIR as COMMAND_LOG_DIR
from .graders.command import reference_patches as command_reference_patches
from .graders.command import RECORD as COMMAND_RECORD
from .graders.command import hidden_problems as command_hidden_problems
from .graders.hidden_tests import task_problems as hidden_task_problems
from .manifest import RepoManifest
from .workspace import Task

GRADE_SCHEMA = "repo_grade.v1"
_PLACEHOLDER_RE = re.compile(r"\{([a-z_]+)\}")
CONTAINER_PATHS = {"run_dir": RUN_DIR, "eval_dir": CONTENT_DIR, "source_dir": SOURCE_DIR}
GRADE_HOME = "grade-home"  # under {run_dir}, which the agent's container never mounts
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
    with ExitStack() as stack:
        argv, extra = (_builtin_entry(ctx, kind, task, builtin, stack) if builtin is not None
                       else _repo_entry(ctx, kind, task))
        home = run_dir / GRADE_HOME
        shutil.rmtree(home, ignore_errors=True)
        home.mkdir()
        _set_git_config_aside(run_dir)
        if kind == "grade":
            (run_dir / "grade.json").unlink(missing_ok=True)  # never read a previous grade as this one
        for log in (f"{kind}.log", f"{kind}.err"):  # an earlier entry point's link would be opened for writing
            (run_dir / log).unlink(missing_ok=True)
        mounts = [Mount(run_dir.resolve(), RUN_DIR), Mount(ctx.content_dir.resolve(), CONTENT_DIR, read_only=True)]
        if builtin == "hidden_tests" and kind == "grade":
            _run_hidden_tests(ctx, task, run_dir, network, mounts, name)
        if builtin == "command" and kind == "grade":
            _run_commands(ctx, task, run_dir, network, mounts, name)
        if builtin == "command" and kind == "oracle":
            _apply_reference(task, run_dir)
        spec = ContainerSpec(image=ctx.image, argv=argv, workdir=WORKSPACE, mounts=mounts + extra + ctx.cache_mounts(),
                             env=ctx.grade_env(task), network=network, name=name, survives_halt=kind == "grade")
        result = ctx.runner.run(spec, stdout=run_dir / f"{kind}.log", stderr=run_dir / f"{kind}.err",
                                timeout_s=ctx.entry_timeout_s)
    if builtin is not None and result.returncode == _NOT_FOUND_EXIT and _python3_not_found_in_stderr(run_dir, kind):
        raise ContainerError(f"{task.raw['grader']} runs on the image's python3, and the image has none on PATH "
                             f"(`{kind}` exited {_NOT_FOUND_EXIT}; see {run_dir / f'{kind}.err'})")
    return result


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
    problem = _stage_hidden(task, run_dir / "workspace")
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


def _run_commands(ctx: EvalContext, task: Task, run_dir: Path, network: str, mounts: list[Mount],
                  name: str | None) -> None:
    """For ``dokimi:command``: copy the hidden files into the workspace, run each argv of ``commands``, then
    ``regression`` and ``cleanup``, each in its own container, and record every exit in the run dir for the
    grader. Every group runs whatever an earlier one exited with (``dokimi.repos.graders.command``)."""
    for entry in (COMMAND_RECORD, COMMAND_LOG_DIR):  # a stale record or log is never read
        _clear(run_dir / entry)
    problem = _stage_hidden(task, run_dir / "workspace", command_hidden_problems)
    record: dict[str, Any] = {"problem": problem, **{group: [] for group in COMMAND_GROUPS}}
    if problem is None:
        (run_dir / COMMAND_LOG_DIR).mkdir()
        for group in COMMAND_GROUPS:
            for k, entry in enumerate(task.raw.get(group) or []):
                record[group].append(_run_argv(ctx, task, run_dir, network, mounts, name, group, k, entry))
    _clear(run_dir / COMMAND_RECORD)  # the commands ran the subject's code with the run dir writable
    fd = os.open(run_dir / COMMAND_RECORD, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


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


def _run_argv(ctx: EvalContext, task: Task, run_dir: Path, network: str, mounts: list[Mount], name: str | None,
              group: str, k: int, entry: dict[str, Any]) -> dict[str, Any]:
    """Run one argv of a ``dokimi:command`` task in its own container; its output goes to ``commands/``."""
    stem = f"{group}-{k}"
    argv = list(entry["argv"])
    spec = ContainerSpec(image=ctx.image, argv=argv, workdir=WORKSPACE, mounts=mounts + ctx.cache_mounts(),
                         env=ctx.grade_env(task), network=network, name=name and f"{name}-{stem}", survives_halt=True)
    logs = run_dir / COMMAND_LOG_DIR
    run = ctx.runner.run(spec, stdout=logs / f"{stem}.out", stderr=logs / f"{stem}.err", timeout_s=ctx.entry_timeout_s)
    return {"name": entry.get("name") or stem, "argv": argv, "rc": run.returncode, "timed_out": run.timed_out,
            "wall_s": run.wall_s}


def _stage_hidden(task: Task, workspace: Path,
                  problems_of: Callable[[dict[str, Any]], list[str]] = hidden_task_problems) -> str | None:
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
        if _linked_in_task(task.dir / HIDDEN_DIR, rel):
            return f"hidden file {rel}: {HIDDEN_DIR}/{rel} in the task is a symbolic link or not a file"
        dest = workspace / rel
        if dest.exists() and not dest.is_symlink() and not dest.is_file():
            return f"hidden file {rel}: the workspace has a directory there"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.unlink(missing_ok=True)  # a link the agent left there is replaced, not written through
        try:
            shutil.copy(task.dir / HIDDEN_DIR / rel, dest)  # with its mode: a 100755 file stays executable
        except OSError as exc:
            return f"hidden file {rel}: {exc}"
    return None


def _linked_in_task(hidden: Path, rel: str) -> bool:
    """Whether ``hidden/<rel>`` is no regular file or is reached through a symbolic link: the copy would
    follow it to a host file that is not the task's."""
    on_the_way = [hidden, *(hidden / p for p in reversed(PurePosixPath(rel).parents[:-1])), hidden / rel]
    return any(p.is_symlink() for p in on_the_way) or not (hidden / rel).is_file()


def _set_git_config_aside(run_dir: Path) -> None:
    """Move the workspace's ``.git/config``, hooks and other config sources to ``agent-git/`` and
    write a plain config: a filter, diff driver, alias or include the agent set does not run in the
    grader. The first move is kept, so a regrade does not overwrite the agent's original: the moves go to
    a directory renamed to ``agent-git/`` after the last one, and a grade after a crash in between finishes them."""
    dot_git = run_dir / "workspace" / ".git"
    aside = run_dir / AGENT_GIT
    if not aside.exists():
        partial = run_dir / f".{AGENT_GIT}.partial"  # a leading dot: no image.env scratch entry can have the name
        if partial.is_symlink() or not partial.is_dir():
            _clear(partial)
            partial.mkdir()
        for name, path in _git_config_sources(dot_git):
            _clear(partial / name)
            path.rename(partial / name)  # atomic: workspace/ is in the run dir, on its file system
        partial.rename(aside)
    for _, path in _git_config_sources(dot_git):  # what a grader wrote since the first move
        _clear(path)
    if dot_git.is_dir() and not dot_git.is_symlink():
        (dot_git / "config").write_text(_PLAIN_GIT_CONFIG, encoding="utf-8")


def _git_config_sources(dot_git: Path) -> list[tuple[str, Path]]:
    """The workspace's git config sources and their names in ``agent-git/``: a ``.git`` file or link (the
    agent's own repository elsewhere: the grader gets none), else the config, hooks and pointers in ``.git/``."""
    if dot_git.is_symlink() or dot_git.is_file():
        return [("dot-git", dot_git)]
    if not dot_git.is_dir():
        return []
    sources = [(name, dot_git / name) for name in ("config", "config.worktree", "commondir", "hooks")]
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
