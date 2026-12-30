# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Offline CLI invocation shared by tool-study tests."""

import json
from pathlib import Path

import pytest

from dokimi.artifacts import schema_errors
from dokimi.cli import build_parser

FIXTURE = Path(__file__).parent / "fixtures" / "artifacts" / "tool_study.v1.json"


def invoke(capsys, *args, code=0):
    parsed = build_parser().parse_args(["tools", *map(str, args), "--json"])
    if code:
        with pytest.raises(SystemExit) as caught:
            parsed.func(parsed)
        assert caught.value.code == code
    else:
        parsed.func(parsed)
    doc = json.loads(capsys.readouterr().out)
    assert schema_errors("cli_output.v1", doc) == []
    return doc
