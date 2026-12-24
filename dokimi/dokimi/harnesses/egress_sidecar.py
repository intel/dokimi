# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The Docker steps of an egress sidecar: an internal network, and the allowlisting proxy on it.

Shared by the task solver (:mod:`.container_agent`) and ``repo run --egress-proxy`` (:mod:`dokimi.repos.egress`).
The proxy itself is :mod:`.egress_proxy`, copied into a Python image; this module only starts it, so a caller
decides what the sidecar is named, which allowlist it holds, and what happens to its decisions.
"""

from __future__ import annotations

import os
import time
from typing import Iterable

from dokimi.docker_cmd import Docker

from . import egress_proxy
from .models import DockerAddressPoolExhausted

PROXY_PORT = 3128
# The sidecar needs only a Python 3 interpreter. Pinned by digest (a tag moves, and
# the sidecar holds the upstream proxy URL); override for a mirror or an offline runner.
PROXY_IMAGE = os.environ.get(
    "DOKIMI_PROXY_IMAGE",
    "python:3.12-slim@sha256:05cda9777409a9c3ffddd94a4c476b79f0769a0b4857f0c7ed9226b6800b0d6f",
)
# The alias the sidecar answers to on its internal network: the agent's HTTP(S)_PROXY names it.
PROXY_ALIAS = "egress"
PROXY_URL = f"http://{PROXY_ALIAS}:{PROXY_PORT}"
AGENT_NO_PROXY = "localhost,127.0.0.1,::1"
PROXY_ENV_NAMES = tuple(name for base in ("HTTPS", "HTTP", "ALL", "FTP", "NO")
                        for name in (f"{base}_PROXY", f"{base.lower()}_proxy"))

_NETWORK_POOL_DIAGNOSTICS = (
    "all predefined address pools have been fully subnetted",
    "could not find an available, non-overlapping IPv4 address pool among the defaults",
)


def create_internal_network(
    docker: Docker,
    label: str,
    network: str,
    log,
    *,
    timeout_message: str = "docker network failed (timed out); see run.log",
) -> None:
    """``docker network create --internal``: no route out for anything on it, the sidecar included on its own."""
    result = docker(
        ["network", "create", "--internal", "--label", label, network], log, check=False
    )
    if result.timed_out:
        raise RuntimeError(timeout_message)
    if result.returncode == 0:
        return
    for message in _NETWORK_POOL_DIAGNOSTICS:
        if message.casefold() in result.stderr.casefold():
            raise DockerAddressPoolExhausted(
                f"Docker: {message}. Check the daemon's default-address-pools and concurrent "
                "isolated networks before retrying."
            )
    raise RuntimeError(f"docker network failed (exit {result.returncode}); see run.log")


def start_sidecar(
    docker: Docker, log, *, name: str, network: str, label: str, allow: Iterable[str], image: str,
    max_seconds: float | None = None,
) -> None:
    """Create the proxy container on the bridge, copy the proxy in, join *network* as :data:`PROXY_ALIAS`, start it,
    and wait until it reports ready. The caller removes the container (``docker rm -f``) once it is done."""
    upstream = [a for k in sorted(egress_proxy.host_env()) for a in ("-e", k)]
    lifetime = ["--max-seconds", str(max_seconds)] if max_seconds is not None else []
    docker(
        [
            "create",
            "--name",
            name,
            "--network",
            "bridge",
            "--label",
            label,
            *upstream,
            image,
            "python",
            "-u",
            "/egress_proxy.py",
            # Listen on the internal network only: not every container on bridge.
            "--bind",
            PROXY_ALIAS,
            "--port",
            str(PROXY_PORT),
            "--allow",
            ",".join(allow),
            *lifetime,
        ],
        log,
    )
    docker(["cp", egress_proxy.__file__, f"{name}:/egress_proxy.py"], log)
    docker(["network", "connect", "--alias", PROXY_ALIAS, network, name], log)
    docker(["start", name], log)
    for _ in range(100):  # the agent must not race a proxy that is not listening yet
        out = docker(["logs", name], log, check=False)
        if '"ready": true' in (getattr(out, "stdout", "") or ""):
            return
        time.sleep(0.2)
    raise RuntimeError(f"egress proxy {name} did not start; see run.log")
