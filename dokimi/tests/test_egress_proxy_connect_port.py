# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The port of a ``CONNECT host:port`` line is the request's own, and 443 when the target names none (#2243).

``int(port_s)`` of the request line is no count read from a result document, so it carries ``# count-ok``;
this pins what it reads. The proxy runs on loopback only and every target here is denied, so no tunnel opens.
"""

from __future__ import annotations

import socket

import pytest

from dokimi.harnesses.egress_proxy import EgressProxy


@pytest.mark.parametrize("target, port", [("example.com:8443", 8443), ("example.com:", 443), ("example.com:abc", 443)])
def test_a_connect_target_is_logged_with_its_port_or_443(target, port):
    proxy = EgressProxy(bind="127.0.0.1", allow=["allowed.example"]).start()
    try:
        with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as sock:
            sock.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
            assert sock.recv(64).startswith(b"HTTP/1.1 403")
    finally:
        proxy.stop()
    assert [(r["host"], r["port"], r["decision"]) for r in proxy.log] == [("example.com", port, "denied")]
