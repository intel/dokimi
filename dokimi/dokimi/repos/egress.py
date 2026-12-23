# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The egress sidecar of ``repo run --egress-proxy``: one per cell, its decisions kept as ``egress.jsonl``.

The cell's agent container joins a per-cell ``--internal`` network, which has no route out, and its proxy variables
point at the sidecar on that network. The sidecar is the allowlisting proxy of :mod:`dokimi.harnesses.egress_proxy`
(the one the task solver uses), and it bridges only the hosts the agent needs. Every request, allowed or refused,
is one row of the cell's ``egress.jsonl``, written next to ``meta.json`` and outside the mounted directories, so the
agent cannot edit it. :meth:`EgressSidecar.close` removes the sidecar and its network; the runner calls it on every
exit path once the agent has run.
"""

from __future__ import annotations

import io
import json
import logging
import re
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Optional

from dokimi.atomic_write import write_text_atomic
from dokimi.docker_cmd import STOP_GRACE_S
from dokimi.harnesses.egress_proxy import (
    host_env,
    llm_hosts,
    loopback_base_urls,
    loopback_host_proxy_urls,
    normalize_entry,
    parse_log,
)
from dokimi.harnesses.egress_sidecar import (
    AGENT_NO_PROXY,
    PROXY_ENV_NAMES,
    PROXY_IMAGE,
    PROXY_URL,
    create_internal_network,
    start_sidecar,
)

from .container import DEFAULT_NAME_PREFIX, RUN_DIR, ContainerError, ContainerRunner, ContainerSpec, DockerError, docker_network
from .harness_profile import PROFILE_DIR

if TYPE_CHECKING:
    from .harness_profile import HarnessProfile
    from .workspace import Task

# What a cell's ``agent.network`` records when its egress runs through the sidecar: not a docker network, and not
# "none" (report.py flags every other network as one the agent reached directly).
PROXIED_NETWORK = "egress-proxy"
EGRESS_FILE = "egress.jsonl"
_DIAGNOSTIC_FILE = "egress-sidecar.log"
_LABEL = "dokimi.egress"  # on the sidecar and its network: find leftovers with it
_BUNDLED_PROVIDER_ENTRIES = {"api.anthropic.com", "bedrock-runtime.*.amazonaws.com"}
_log = logging.getLogger(__name__)


def allowed_hosts(hosts: Iterable[str]) -> tuple[str, ...]:
    """The sidecar's allowlist: each host as ``host:port`` (443 by default). A wildcard or a malformed entry is a
    :class:`ContainerError` before any container starts, since the proxy matches exact entries only."""
    try:
        return tuple(sorted({normalize_entry(str(h)) for h in hosts}))
    except ValueError as exc:
        raise ContainerError(f"--egress-proxy: {exc}") from exc


def agent_proxy_env() -> dict[str, str]:
    """Set each proxy variable Docker can inject, in both cases."""
    return {name: AGENT_NO_PROXY if name.lower() == "no_proxy" else PROXY_URL for name in PROXY_ENV_NAMES}


def _slug(cell: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "-", cell)[:80].strip("-.") or "cell"


def egress_hosts(profile: HarnessProfile, task: Task) -> tuple[str, ...]:
    """Validate proxy endpoints and resolve the bundled Claude profile's provider hosts."""
    provider_env = profile.env(Path(RUN_DIR) / "config").resolve()
    try:
        if loopback_base_urls(provider_env, endpoint_env=profile.endpoint_env) or loopback_host_proxy_urls(host_env()):
            raise ContainerError("--egress-proxy cannot reach a provider or host proxy on host loopback")
    except ValueError as exc:
        raise ContainerError("--egress-proxy: invalid provider or host proxy endpoint") from exc
    hosts = tuple(profile.egress)
    if profile.name == "claude-code" and Path(profile.path).resolve() == PROFILE_DIR / "claude-code.yaml":
        try:
            provider_hosts = llm_hosts(provider_env)
        except ValueError as exc:
            raise ContainerError("--egress-proxy: invalid Claude provider endpoint") from exc
        hosts = tuple(host for host in hosts if host not in _BUNDLED_PROVIDER_ENTRIES)
        hosts += tuple(provider_hosts)
    return hosts + tuple(task.egress)


def egress_inputs(on: bool) -> dict[str, Any]:
    """The execution-id input of the flag: nothing when off, so the cells of a run without it keep their ids."""
    return {"egress_proxy": True} if on else {}


def proxied_network(profile: HarnessProfile, task: Task) -> str:
    """The agent network of a cell with a sidecar: its allowlist is checked before any container starts."""
    allowed_hosts(egress_hosts(profile, task))
    return PROXIED_NETWORK


def grader_network(network: str, task: Task, proxy_agent: bool) -> str:
    """Grade under the image policy when the task's allowlist is handled by the agent's sidecar."""
    return docker_network(network, () if proxy_agent else task.egress)


class NoSidecar:
    """No sidecar: the cell runs as it did before ``--egress-proxy``."""

    def configure(self, spec: ContainerSpec) -> ContainerSpec:
        return spec

    def result_fields(self) -> dict[str, Any]:
        return {}

    def __enter__(self) -> "NoSidecar":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def open_for_cell(on: bool, runner: ContainerRunner, rd: Path, profile: HarnessProfile, task: Task,
                  timeout_s: float) -> EgressSidecar | NoSidecar:
    """The cell's :class:`EgressSidecar` when *on*, else a :class:`NoSidecar`. As a context manager it is closed on exit."""
    if not on:
        return NoSidecar()
    return EgressSidecar.open(runner, rd.name, egress_hosts(profile, task), rd=rd,
                              max_seconds=timeout_s + STOP_GRACE_S + 30)


@dataclass
class EgressSidecar:
    """One cell's sidecar: :attr:`network` is the agent's network, :attr:`name` the proxy container."""

    runner: ContainerRunner
    name: str
    network: str
    allow: tuple[str, ...]
    log: io.StringIO
    rows: Optional[list[dict[str, Any]]] = (
        None  # None: the sidecar's log could not be read, so the requests are unknown
    )
    removed: bool = False
    _closed: bool = False
    rd: Optional[Path] = None  # the cell's dir, where the context manager's exit writes egress.jsonl

    @classmethod
    def open(cls, runner: ContainerRunner, cell: str, allow: Iterable[str], *, rd: Path | None = None,
             max_seconds: float | None = None) -> "EgressSidecar":
        """Create the internal network and start the sidecar on it. A failure removes what was made, then raises."""
        entries = allowed_hosts(allow)
        prefix = getattr(runner, "name_prefix", DEFAULT_NAME_PREFIX)
        stem = f"{prefix}-{_slug(cell)}-{uuid.uuid4().hex[:8]}"
        sidecar = cls(
            runner=runner,
            name=f"{stem}-egress",
            network=f"{stem}-net",
            allow=entries,
            log=io.StringIO(),
            rd=rd,
        )
        try:
            if rd is not None:
                (rd / EGRESS_FILE).unlink(missing_ok=True)
            create_internal_network(
                runner.docker_call,
                f"{_LABEL}={sidecar.network}",
                sidecar.network,
                sidecar.log,
                timeout_message="docker network failed (timed out); see run.log",
            )
            start_sidecar(
                runner.docker_call,
                sidecar.log,
                name=sidecar.name,
                network=sidecar.network,
                label=f"{_LABEL}={sidecar.network}",
                allow=entries,
                image=PROXY_IMAGE,
                max_seconds=max_seconds,
            )
        except BaseException as exc:  # also Ctrl-C: nothing made here may outlive the cell
            sidecar._remove()
            if rd is not None:
                sidecar._save_diagnostic(rd)
            if isinstance(exc, DockerError) or (isinstance(exc, RuntimeError) and not isinstance(exc, ContainerError)):
                message = str(exc).removesuffix("; see run.log")
                raise DockerError(f"{message}; see {rd / _DIAGNOSTIC_FILE}" if rd else message) from exc
            raise
        return sidecar

    def configure(self, spec: ContainerSpec) -> ContainerSpec:
        return replace(spec, network=self.network, own_network=True,
                       env={**spec.env, **agent_proxy_env()},
                       pass_env=tuple(name for name in spec.pass_env if name not in PROXY_ENV_NAMES))

    def result_fields(self) -> dict[str, Any]:
        return {"egress_proxy": self.summary()}

    def __enter__(self) -> "EgressSidecar":
        return self

    def __exit__(self, *exc: object) -> None:
        if self.rd is not None:
            self.close(self.rd)
        else:
            self._remove()

    def close(self, rd: Path) -> None:
        """Keep the decisions as ``rd/egress.jsonl`` (an unreadable log writes none), then remove the sidecar and its
        network. Safe to call twice. A write that fails leaves the requests unknown, and the cleanup still runs."""
        if self._closed:
            return
        self._closed = True
        try:
            logs = self.runner.docker_call(["logs", self.name], self.log, check=False)
            if logs.ok and not logs.truncated:
                rows = parse_log(logs.stdout)
                write_text_atomic(rd / EGRESS_FILE, "".join(json.dumps(row) + "\n" for row in rows))
                self.rows = rows
            else:
                self.log.write("\n[egress] Docker logs failed or were truncated; requests are unknown\n")
        except OSError as exc:
            self.log.write(f"\n[egress] Cannot publish decisions: {exc}\n")
        finally:
            self._remove()
            self._save_diagnostic(rd)

    def summary(self) -> dict[str, Any]:
        """What ``result.json`` records of the sidecar: the allowlist, the requests, and whether they are known."""
        requests = denied = None
        if self.rows is not None:
            denied = sum(r.get("decision") == "denied" for r in self.rows)
            requests = denied + sum(r.get("decision") == "allowed" for r in self.rows)
        return {
            "network": self.network,
            "allow": list(self.allow),
            "log_known": self.rows is not None,
            "requests": requests,
            "denied": denied,
            "removed": self.removed,
        }

    def _remove(self) -> None:
        container_removed = self._cleanup(["rm", "-f", self.name])
        network_removed = self._cleanup(["network", "rm", self.network])
        self.removed = container_removed and network_removed

    def _cleanup(self, args: list[str]) -> bool:
        try:
            result = self.runner.docker_call(args, self.log, check=False)
        except OSError as exc:
            self.log.write(f"\n[egress] Docker {' '.join(args)} could not run: {exc}\n")
            return False
        if not result.ok:
            why = "timed out" if result.timed_out else f"exit {result.returncode}"
            self.log.write(f"\n[egress] Docker {' '.join(args)} failed ({why})\n")
        return result.ok

    def _save_diagnostic(self, rd: Path) -> None:
        try:
            write_text_atomic(rd / _DIAGNOSTIC_FILE, self.log.getvalue(), errors="replace")
        except OSError as exc:
            _log.warning("Could not write sidecar diagnostics in %s: %s", rd, exc)
