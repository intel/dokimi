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
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Optional

from dokimi.harnesses.egress_proxy import normalize_entry, parse_log
from dokimi.harnesses.egress_sidecar import (
    PROXY_ALIAS,
    PROXY_IMAGE,
    PROXY_PORT,
    create_internal_network,
    start_sidecar,
)

from .container import ContainerError, ContainerRunner, DockerError

if TYPE_CHECKING:
    from .harness_profile import HarnessProfile
    from .workspace import Task

# What a cell's ``agent.network`` records when its egress runs through the sidecar: not a docker network, and not
# "none" (report.py flags every other network as one the agent reached directly).
PROXIED_NETWORK = "egress-proxy"
# What the agent's clients must not send to the sidecar: the loopback addresses.
AGENT_NO_PROXY = "localhost,127.0.0.1,::1"
EGRESS_FILE = "egress.jsonl"
_LABEL = "dokimi.egress"  # on the sidecar and its network: find leftovers with it


def allowed_hosts(hosts: Iterable[str]) -> tuple[str, ...]:
    """The sidecar's allowlist: each host as ``host:port`` (443 by default). A wildcard or a malformed entry is a
    :class:`ContainerError` before any container starts, since the proxy matches exact entries only."""
    try:
        return tuple(sorted({normalize_entry(str(h)) for h in hosts}))
    except ValueError as exc:
        raise ContainerError(f"--egress-proxy: {exc}") from exc


def agent_proxy_env() -> dict[str, str]:
    """The proxy variables of the agent's container: every request goes to the sidecar, loopback does not."""
    values = {}
    for base in ("HTTPS", "HTTP"):
        values[f"{base}_PROXY"] = values[f"{base.lower()}_proxy"] = (
            f"http://{PROXY_ALIAS}:{PROXY_PORT}"
        )
    values["NO_PROXY"] = values["no_proxy"] = AGENT_NO_PROXY
    return values


def _slug(cell: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "-", cell)[:80].strip("-.") or "cell"


def egress_hosts(profile: HarnessProfile, task: Task) -> tuple[str, ...]:
    """The hosts an agent of this profile and task must reach: the harness profile's and the task's ``egress``."""
    return tuple(profile.egress) + tuple(task.egress)


def egress_inputs(on: bool) -> dict[str, Any]:
    """The execution-id input of the flag: nothing when off, so the cells of a run without it keep their ids."""
    return {"egress_proxy": True} if on else {}


def proxied_network(profile: HarnessProfile, task: Task) -> str:
    """The agent network of a cell with a sidecar: its allowlist is checked before any container starts."""
    allowed_hosts(egress_hosts(profile, task))
    return PROXIED_NETWORK


class NoSidecar:
    """No sidecar: the cell runs as it did before ``--egress-proxy``."""

    own_network = False

    def network_for(self, network: str) -> str:
        return network

    def proxy_env(self) -> dict[str, str]:
        return {}

    def result_fields(self) -> dict[str, Any]:
        return {}

    def __enter__(self) -> "NoSidecar":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def open_for_cell(on: bool, runner: ContainerRunner, rd: Path, profile: HarnessProfile, task: Task):
    """The cell's :class:`EgressSidecar` when *on*, else a :class:`NoSidecar`. As a context manager it is closed on exit."""
    if not on:
        return NoSidecar()
    sidecar = EgressSidecar.open(runner, rd.name, egress_hosts(profile, task))
    sidecar.rd = rd
    return sidecar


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
    def open(cls, runner: ContainerRunner, cell: str, allow: Iterable[str]) -> "EgressSidecar":
        """Create the internal network and start the sidecar on it. A failure removes what was made, then raises."""
        entries = allowed_hosts(allow)
        stem = f"dokimi-{_slug(cell)}-{uuid.uuid4().hex[:8]}"
        sidecar = cls(
            runner=runner,
            name=f"{stem}-egress",
            network=f"{stem}-net",
            allow=entries,
            log=io.StringIO(),
        )
        try:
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
            )
        except BaseException as exc:  # also Ctrl-C: nothing made here may outlive the cell
            sidecar._remove()
            if isinstance(exc, RuntimeError) and not isinstance(
                exc, ContainerError
            ):  # a machinery failure: infra
                raise DockerError(str(exc)) from exc
            raise
        return sidecar

    def proxy_env(self) -> dict[str, str]:
        return agent_proxy_env()

    @property
    def own_network(self) -> bool:
        return True

    def network_for(self, network: str) -> str:
        return self.network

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
            if not logs.timed_out and logs.returncode == 0:
                self.rows = parse_log(logs.stdout)
                (rd / EGRESS_FILE).write_text(
                    "".join(json.dumps(r) + "\n" for r in self.rows),
                    encoding="utf-8",
                    errors="strict",
                )
        except OSError:
            self.rows = None
        finally:
            self._remove()

    def summary(self) -> dict[str, Any]:
        """What ``result.json`` records of the sidecar: the allowlist, the requests, and whether they are known."""
        rows = self.rows or []
        return {
            "network": self.network,
            "allow": list(self.allow),
            "log_known": self.rows is not None,
            "requests": len(rows) if self.rows is not None else None,
            "denied": sum(1 for r in rows if r.get("decision") == "denied"),
            "removed": self.removed,
        }

    def _remove(self) -> None:
        self.runner.docker_call(["rm", "-f", self.name], self.log, check=False)
        gone = self.runner.docker_call(["network", "rm", self.network], self.log, check=False)
        self.removed = gone.returncode == 0 and not gone.timed_out
