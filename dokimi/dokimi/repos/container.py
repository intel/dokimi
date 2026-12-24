# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Containers for agent runs and entry points (contract §1.1, §2).

Every container is started the same way, whatever the image's ``ENTRYPOINT``:

- ``--entrypoint ''``, so the spec's argv is the whole command;
- ``--init``, so a daemonizing build server (Bazel) is reaped and its cache
  writes are not lost on shutdown;
- ``--security-opt no-new-privileges`` and ``--cap-drop ALL``, so a sudo or
  setuid binary in the image cannot make the command root and leave root-owned
  files in the bind mounts; ``--pids-limit`` against a fork bomb, high enough
  for a parallel build;
- the caller's uid and gid, so files in the run directory stay the caller's;
  ``HOME`` and ``USER`` are always set, because a uid with no passwd entry
  breaks ``getpass`` and Bazel's ``$USER``;
- fixed paths: ``{run_dir}`` is ``/eval/run``, ``{eval_dir}`` ``/eval/content``
  and ``{source_dir}`` ``/eval/source``;
- every mount is an explicit bind mount (caches and ``HOME`` never land on the
  container layer, which once filled the docker root);
- the framework's environment (``HOME``, ``USER``, ``image.env``, the profile's
  ``env_set``) is passed as ``-e NAME=value``; host values the harness profile
  allow-lists (credentials among them) are passed by name (``-e NAME``) from
  the docker CLI's own environment, so a credential never appears in an argv
  or a process list. The CLI itself runs with the host environment: the
  container's ``HOME`` would hide ``~/.docker`` and break rootless runtimes.

:class:`DockerRunner` builds the docker argv and starts it through
:mod:`dokimi.docker_cmd` (the one module that spells docker) and
:mod:`dokimi.process`. Tests use a fake runner with the same
:class:`ContainerRunner` interface, or give :class:`DockerRunner` a
:class:`dokimi.process.FakeRunner`.
"""

from __future__ import annotations

import contextlib
import logging
import math
import os
import re
import threading
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol

from dokimi import docker_cmd, process
from dokimi.container_policy import Group, repo_container_policy
from dokimi.docker_cmd import (  # noqa: F401  (re-exported: the names callers have always imported from here)
    BUILD_TIMEOUT_S,
    INFRA_EXIT,
)
from dokimi.docker_cmd import CALL_TIMEOUT_S as DOCKER_CALL_TIMEOUT_S  # noqa: F401

RUN_DIR = "/eval/run"
WORKSPACE = f"{RUN_DIR}/workspace"
AGENT_GIT = "agent-git"  # where grading preserves the workspace's Git config and hooks
CONTENT_DIR = "/eval/content"
SOURCE_DIR = "/eval/source"
HARNESS_DIR = "/eval/harness"
SUPPORT_DIR = "/eval/support"
GRADERS_DIR = "/eval/graders"  # the built-in graders, mounted read-only into the grading container only
NETWORKS = ("none", "bridge", "host")
DEFAULT_NAME_PREFIX = "dokimi"  # the first part of every container name; --container-prefix replaces it
NAME_PREFIX_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")  # what docker accepts in a container name

# The named containers a run has started and not yet returned: the kill of each, and whether a halt spares it
# (a grading container, contract §9). Ctrl-C reaches only the main thread, so a batch kills them by name.
_log = logging.getLogger(__name__)
_live_lock = threading.Lock()
_live: dict[str, tuple[Callable[[], None], bool]] = {}
_halted = False
_halts = 0  # counts the halts: a run that returns across one was killed by it, or came too late to be a result


class BatchInterrupted(BaseException):
    """A cell of a batch that Ctrl-C interrupted: it is dropped with nothing recorded, so a resume runs it again.

    A BaseException, so that a cell's own ``except Exception`` cannot grade it as a failed run. ``charged_usd`` is
    what the cell's agent charged before the interrupt (set by the caller that knows it; zero when none ran)."""

    charged_usd = 0.0


def _track(name: str | None, stop: Callable[[], None], survives: bool = False) -> int:
    with _live_lock:
        if _halted and not survives:
            raise BatchInterrupted("the batch was interrupted: no container is started after Ctrl-C")
        if name:
            _live[name] = (stop, survives)
        return _halts


def _halted_since(mark: int) -> bool:
    with _live_lock:
        return _halts != mark


def _untrack(name: str | None) -> None:
    with _live_lock:
        _live.pop(name or "", None)


def halt_and_kill_started() -> None:
    """Refuse every container not yet started, and kill each named container that is still running, by its name,
    except the ones that survive a halt (grading containers: their cell is past its agent, and it is recorded).

    A container started after the halt is refused, unless it survives one; one registered before it is killed
    unless it survives one. Killing again is harmless, so a caller may repeat this while the cells that started
    containers are still running."""
    global _halted, _halts
    with _live_lock:
        _halted = True
        _halts += 1
        stops = [stop for stop, survives in _live.values() if not survives]
    pending: BaseException | None = None
    for stop in stops:
        try:
            with contextlib.suppress(Exception):  # a kill that fails leaves the next call to retry it
                stop()
        except BaseException as exc:  # noqa: BLE001 - a Ctrl-C in one kill must not skip the others: raised after them
            pending = pending or exc
    if pending is not None:
        raise pending


def halted() -> bool:
    """Whether a halt is set: a cell that has not started its work drops instead of starting it."""
    with _live_lock:
        return _halted


def clear_halt() -> None:
    """Accept containers again, once no cell is running (the batch that halted them has returned)."""
    global _halted
    with _live_lock:
        _halted = False


class ContainerError(RuntimeError):
    """The container runtime failed, as opposed to the command inside it."""


class DockerError(ContainerError):
    """The docker CLI or daemon could not run, answer or start a container (infra, exit 5). A build of the
    manifest's image that fails is a :class:`ContainerError`, not this (config, exit 1)."""


class EgressNotImplemented(ContainerError):
    """The requested network cannot provide the per-host egress a run needs (contract §2)."""


@dataclass(frozen=True)
class Mount:
    host: Path
    container: str
    read_only: bool = False


@dataclass
class ContainerSpec:
    image: str
    argv: list[str]
    workdir: str = WORKSPACE
    mounts: list[Mount] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)  # values set in the container
    pass_env: tuple[str, ...] = ()  # host variables forwarded by name (credentials)
    network: str = "none"
    name: str | None = None
    user: str | None = None
    # ``network`` is a per-run network the caller created (the egress sidecar's internal one), not one of NETWORKS.
    own_network: bool = False
    survives_halt: bool = False  # a grading container: a Ctrl-C lets it finish, and it may start during the halt


@dataclass
class ContainerResult:
    returncode: int | None
    timed_out: bool
    wall_s: float

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out


class ContainerSession(Protocol):
    """A running container the host executes commands in: each :meth:`exec` is one command, and its result is the
    exit status the host got from that call, not anything the command wrote."""

    def exec(self, argv: list[str], *, stdout: Path, stderr: Path, timeout_s: float,
             input: bytes | None = None) -> ContainerResult: ...

    def alive(self) -> bool:
        """Whether the container is still running: asked after a command exits non-zero, because docker's own
        failures and the command's exit status can both be any value (docker's 125 is the command's too)."""
        ...


class ContainerRunner(Protocol):
    def run(self, spec: ContainerSpec, *, stdout: Path, stderr: Path, timeout_s: float) -> ContainerResult: ...

    def session(self, spec: ContainerSpec, *, stdout: Path, stderr: Path) -> contextlib.AbstractContextManager[
            ContainerSession]: ...

    def build(self, context: Path, dockerfile: Path, tag: str, network: str | None = None,
              timeout_s: float = BUILD_TIMEOUT_S) -> None: ...

    def image_exists(self, tag: str) -> bool: ...

    def docker_call(self, args: list[str], log, *, check: bool = True) -> process.Completed:
        """One ``docker`` subcommand (the sidecar's network and container steps); its output goes to *log*."""
        ...


def host_user() -> str | None:
    """``uid:gid`` of this process, or ``None`` where there is no POSIX uid (Windows)."""
    if hasattr(os, "getuid"):
        return f"{os.getuid()}:{os.getgid()}"
    return None


def _run_tracked(name: str | None, stop: Callable[[], None], argv: list[str], *, stdout: Path, stderr: Path,
                 timeout_s: float, runner: process.Runner, survives: bool = False) -> ContainerResult:
    """Run docker with its output held open and its name tracked for a halt. A halt that lands while it runs makes
    its exit no result: it raises BatchInterrupted, unless the container survives a halt."""
    with contextlib.ExitStack() as held:
        # A FIFO with no reader blocks in these opens, before the name is tracked: a Ctrl-C there kills nothing.
        # The writers stay open to the end: closing one before docker opens it would send its reader EOF.
        for out in (stdout, stderr):
            held.enter_context(open(out, "ab"))
        try:
            mark = _track(name, stop, survives)  # before docker starts: a batch that is interrupted starts nothing more
            result = run_process(argv, env=process.Env.inherit(), stdout=stdout, stderr=stderr,
                                 timeout_s=timeout_s, on_timeout=stop, runner=runner)
        except KeyboardInterrupt:
            # Ctrl-C reaches only the CLI's group: a container that ignores SIGTERM outlives it.
            try:
                stop()
            except BaseException:  # noqa: BLE001, S110 - a second Ctrl-C must not hide the first
                pass
            raise
        finally:
            _untrack(name)
    if not survives and _halted_since(mark):  # a halt killed this container, or came while it ran: no result
        raise BatchInterrupted("the batch was interrupted while this container ran")
    return result


class DockerRunner:
    """Run containers with the docker CLI."""

    def __init__(self, docker: str = docker_cmd.BINARY, runner: process.Runner = process.run, *,
                 name_prefix: str = DEFAULT_NAME_PREFIX, cpus: float | None = None):
        if not NAME_PREFIX_RE.fullmatch(name_prefix):
            raise ContainerError(f"container prefix {name_prefix!r} is not a docker name: use letters, digits, "
                                 "'_', '.' or '-', starting with a letter or digit")
        # Docker uses a 100,000 µs period and requires a quota of at least 1,000 µs.
        if cpus is not None and not (math.isfinite(cpus) and cpus >= 0.01):
            raise ContainerError(f"--cpus must be finite and at least 0.01, got {cpus!r}")
        self.docker = docker
        self.runner = runner
        self.name_prefix = name_prefix  # every container this runner starts is named with it
        self.cpus = cpus  # docker --cpus: caps each container's CPU time, so a shared host is not starved

    def argv(self, spec: ContainerSpec, *, detach: bool = False) -> list[str]:
        if spec.network not in NETWORKS and not spec.own_network:
            raise ContainerError(f"unknown network {spec.network!r} (known: {', '.join(NETWORKS)})")
        policy = repo_container_policy(spec.network, cpus=self.cpus)
        user = spec.user or host_user()
        try:
            mounts = docker_cmd.mount_args((m.host, m.container, m.read_only) for m in spec.mounts)
        except ValueError as exc:
            raise ContainerError(str(exc)) from exc
        layout: list[Group | list[str]] = [
            ["-d"] if detach else [], ["--rm"], "init", "hardening", "pids", "resource", "network",
            ["-w", spec.workdir],
            ["--name", spec.name] if spec.name else [],
            ["--user", user] if user else [],
            mounts,
            docker_cmd.env_args(spec.env, spec.pass_env),
            ["--entrypoint", ""],
        ]
        return [self.docker, *docker_cmd.run_spec(policy, layout, spec.image, spec.argv)]

    def _named(self, name: str | None) -> str | None:
        """``name`` with the default prefix replaced by this runner's, so the kill by name finds the container."""
        if name is None or not name.startswith(DEFAULT_NAME_PREFIX + "-"):
            return name
        return self.name_prefix + name[len(DEFAULT_NAME_PREFIX):]

    def run(self, spec: ContainerSpec, *, stdout: Path, stderr: Path, timeout_s: float) -> ContainerResult:
        for m in spec.mounts:
            if not m.host.exists():  # the container cannot start without it (a scratch dir that vanished): infra
                raise DockerError(f"mount source does not exist: {m.host}")
        spec = replace(spec, name=self._named(spec.name))

        def stop() -> None:
            if spec.name:
                self._kill(spec.name)

        # -e NAME reads the forwarded values from the CLI's own environment: the caller's.
        result = _run_tracked(spec.name, stop, self.argv(spec), stdout=stdout, stderr=stderr, timeout_s=timeout_s,
                              runner=self.runner, survives=spec.survives_halt)
        if docker_cmd.failed_to_start(result.returncode, result.timed_out):
            tail = stderr.read_text(encoding="utf-8", errors="replace").strip()[-500:]
            raise DockerError(f"docker run failed: {tail}")
        return result

    def docker_call(self, args: list[str], log, *, check: bool = True) -> process.Completed:
        """One ``docker`` subcommand; a failure (exit or timeout) is a :class:`DockerError` when *check*."""
        from dokimi.harnesses.network_policy import redact

        timeout = docker_cmd.STEP_TIMEOUT_S if args[:1] == ["create"] else docker_cmd.CALL_TIMEOUT_S
        proc = self.runner([self.docker, *args], timeout=timeout, env=process.Env.inherit())
        log.write(f"$ docker {' '.join(args)}\n")
        log.write(redact(proc.stdout) + redact(proc.stderr))
        if check and (proc.timed_out or proc.returncode != 0):
            tail = redact(proc.stderr or proc.stdout).strip()[-300:]
            why = f"timed out after {timeout:g}s" if proc.timed_out else f"exit {proc.returncode}"
            raise DockerError(f"docker {args[0]} failed ({why}): {tail}")
        return proc

    def _kill(self, name: str) -> None:
        try:
            self.runner([self.docker, *docker_cmd.kill_args(name)], timeout=docker_cmd.CALL_TIMEOUT_S,
                        env=process.Env.inherit())
        except OSError:
            pass  # still a timed-out or interrupted run; the container may outlive it
        except Exception:  # noqa: BLE001 - a bug here must not pass unseen: the kill is retried, so log each one
            _log.exception("docker kill of %s failed", name)

    @contextlib.contextmanager
    def session(self, spec: ContainerSpec, *, stdout: Path, stderr: Path) -> Iterator[ContainerSession]:
        """Start ``spec`` detached, running its argv (an idle command), and hand back a session whose ``exec`` runs
        each command in that one container with ``docker exec``. The container is killed when the session ends, by a
        return, an error or a Ctrl-C (which ends the step in flight with it). A halt does not stop the session: it
        survives a halt like any grading container, so it may start during one. Nothing ends the idle command by
        itself, so a host killed with SIGKILL leaves the container running."""
        for m in spec.mounts:
            if not m.host.exists():
                raise DockerError(f"mount source does not exist: {m.host}")
        name = self._named(spec.name) or f"{self.name_prefix}-session-{uuid.uuid4().hex[:12]}"

        def stop() -> None:
            self._kill(name)

        _track(name, stop, survives=True)  # before docker starts: a batch that is interrupted starts nothing more
        try:
            started = run_process(self.argv(replace(spec, name=name), detach=True), env=process.Env.inherit(),
                                  stdout=stdout, stderr=stderr, timeout_s=docker_cmd.CALL_TIMEOUT_S, runner=self.runner)
            if started.returncode != 0:
                tail = stderr.read_text(encoding="utf-8", errors="replace").strip()[-500:]
                raise DockerError(f"docker run failed: {tail}")
            yield _DockerSession(self.docker, name, self.runner)
        finally:
            _untrack(name)
            stop()

    def build(self, context: Path, dockerfile: Path, tag: str, network: str | None = None,
              timeout_s: float = BUILD_TIMEOUT_S) -> None:
        argv = [self.docker, *docker_cmd.build_args(context, dockerfile, tag, network=network)]
        _warn_credential_build_args(dockerfile)
        try:
            proc = self.runner(argv, timeout=timeout_s, env=process.Env.inherit())
        except OSError as exc:
            raise DockerError(f"docker build {tag}: cannot run {self.docker!r}: {exc}") from exc
        if proc.timed_out:
            raise ContainerError(f"docker build {tag} timed out after {timeout_s:g}s (--timeout build=SEC):\n"
                                 f"{(proc.stderr or proc.stdout)[-3000:]}")
        if proc.returncode:
            kind = DockerError if _daemon_unreachable(proc.stderr) else ContainerError
            raise kind(f"docker build {tag} failed:\n{(proc.stderr or proc.stdout)[-3000:]}")

    def image_exists(self, tag: str) -> bool:
        try:
            proc = self.runner([self.docker, *docker_cmd.inspect_image_args(tag)], timeout=docker_cmd.CALL_TIMEOUT_S,
                               env=process.Env.inherit(), capture_stdout=False)
        except OSError as exc:
            raise DockerError(f"docker image inspect {tag}: cannot run {self.docker!r}: {exc}") from exc
        if proc.timed_out:  # a daemon that does not answer would only hang the build next
            raise DockerError(f"docker image inspect {tag}: no answer in {docker_cmd.CALL_TIMEOUT_S}s")
        if proc.returncode == 0:
            return True
        if _daemon_unreachable(proc.stderr):  # not "no such image": the daemon itself did not answer
            raise DockerError(f"docker image inspect {tag}: {(proc.stderr or '').strip()[-500:]}")
        return False


class _DockerSession:
    """The ``docker exec`` side of :meth:`DockerRunner.session`: one command per call, in the started container."""

    def __init__(self, docker: str, name: str, runner: process.Runner):
        self._docker, self._name, self._runner = docker, name, runner

    def exec(self, argv: list[str], *, stdout: Path, stderr: Path, timeout_s: float,
             input: bytes | None = None) -> ContainerResult:
        interactive = ["-i"] if input is not None else []
        return run_process([self._docker, "exec", *interactive, self._name, *argv], env=process.Env.inherit(),
                           stdout=stdout, stderr=stderr, timeout_s=timeout_s, runner=self._runner, input=input)

    def alive(self) -> bool:
        try:
            proc = self._runner([self._docker, "inspect", "-f", "{{.State.Running}}", self._name],
                                timeout=docker_cmd.CALL_TIMEOUT_S, env=process.Env.inherit())
        except OSError:
            return False
        return not proc.timed_out and proc.returncode == 0 and proc.stdout.strip() == "true"


_DAEMON_DIAGNOSTIC = re.compile(r"^(?:(?:error|docker):\s+)?(?:got\s+)?(?:cannot connect to the docker daemon|"
                                r"failed to connect to the docker api|"
                                r"error during connect|permission denied while trying to connect to the docker (?:daemon|api))")


def _daemon_unreachable(stderr: str | None) -> bool:
    """True when the docker CLI says, in its last lines, that it could not reach the daemon (down, or no permission on
    its socket). Only a line opening with the CLI's own diagnostic counts: BuildKit repeats a RUN command in its last line."""
    lines = [ln.strip().lower() for ln in (stderr or "").splitlines() if ln.strip()][-2:]
    return any(_DAEMON_DIAGNOSTIC.match(ln) for ln in lines)


def _warn_credential_build_args(dockerfile: Path) -> None:
    """Warn about each proxy build-arg that *dockerfile* declares with ``ARG`` and whose host value carries
    credentials: docker records that value in the image history. The value itself is written nowhere."""
    from dokimi.harnesses.network_policy import PhasePolicy, credential_build_args  # lazy: the package imports every harness

    text = dockerfile.read_text(encoding="utf-8", errors="replace") if dockerfile.is_file() else ""
    # docker_cmd.build_args passes every set proxy variable, whatever the network: a public build's set.
    for name in credential_build_args(text, PhasePolicy("public")):
        _log.warning("[build] WARNING: %s declares ARG %s and the host's %s carries credentials: docker records "
                     "the value in the image history (docker history). Remove the ARG from the Dockerfile to keep "
                     "the credentials out of the image.", dockerfile.name, name, name)


def run_process(argv: list[str], *, env: process.Env | dict[str, str], stdout: Path, stderr: Path,
                timeout_s: float, cwd: Path | None = None, on_timeout: Callable[[], None] | None = None,
                runner: process.Runner = process.run, input: bytes | None = None) -> ContainerResult:
    """Run ``argv`` with its output in the files ``stdout`` and ``stderr``. On a timeout or an
    interrupt its process group gets SIGTERM, then SIGKILL after :data:`dokimi.docker_cmd.STOP_GRACE_S`; after a
    timeout ``on_timeout`` runs. A ``dict`` ``env`` is exactly the child's environment.

    When the command exits, whatever it left running in its group is killed."""
    policy = env if isinstance(env, process.Env) else process.Env.only((), env)
    done = runner(argv, env=policy, cwd=cwd, timeout=timeout_s, stdout_to=stdout, stderr_to=stderr,
                  term_grace=docker_cmd.STOP_GRACE_S, input=input)
    if done.timed_out and on_timeout is not None:
        on_timeout()
    return ContainerResult(returncode=None if done.timed_out else done.returncode, timed_out=done.timed_out,
                           wall_s=round(done.elapsed_sec, 1))


def docker_network(network: str, egress: tuple[str, ...] = ()) -> str:
    """The docker network for a manifest ``image.network`` plus a task's ``egress`` (contract §2)."""
    if network == "public":
        return "bridge"
    if network != "none":
        raise ContainerError(f"unknown image.network {network!r}")
    if egress:
        raise EgressNotImplemented(
            "per-host egress is unavailable for graders and task checks: this task needs " + ", ".join(egress))
    return "none"
