# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Trace consistency's write labels when Bash can choose more than one directory."""

import json

import pytest
from test_context_consistency import _trace

from dokimi.context.consistency import parse_run


def _trace_in_workspace(*steps):
    init, calls = _trace(*steps).split("\n", 1)
    return json.dumps({**json.loads(init), "cwd": "/w"}) + "\n" + calls


@pytest.mark.parametrize("command", [
    "cd a || cd /b && echo x > f.py",
    "test -d build || cd sub && echo x > f.py",
    "cd a && true || echo x > f.py",
])
def test_cd_in_an_or_list_does_not_assume_which_path_ran(command):
    run = parse_run(_trace_in_workspace(("Read", {"file_path": "/w/a/f.py"}),
                                        ("Bash", {"command": command})))
    assert [(ev.change, ev.input["file_path"]) for ev in run.events if ev.write] == [("", "f.py")]
