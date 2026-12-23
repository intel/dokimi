# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A fake network for the tests of the ``--online`` checks (``catalog check``, ``repo scan``): no real request."""

from __future__ import annotations

import socket

import httpx


class Web:
    """A fake network. ``answers`` maps ``(method, url)`` or ``url`` to a status code or an exception."""

    def __init__(self, answers=None, default=200):
        self.answers = answers or {}
        self.default = default
        self.requests: list[tuple[str, str]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append((request.method, url))
        answer = self.answers.get((request.method, url), self.answers.get(url, self.default))
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle), follow_redirects=True)

    def hits(self, url: str) -> int:
        return sum(1 for _, seen in self.requests if seen == url)


def dns_failure() -> httpx.ConnectError:
    """What a host that does not exist raises: a connect error whose cause is the resolver's "no such name"."""
    error = httpx.ConnectError("[Errno -2] Name or service not known")
    error.__cause__ = socket.gaierror(socket.EAI_NONAME, "Name or service not known")
    return error
