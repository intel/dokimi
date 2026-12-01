# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The exit code of a `repo run` batch, from its summary (docs/quickstart.md, exit-code table rows 1, 3 and 5)."""

from __future__ import annotations

import pytest

from dokimi.commands.repo_run import _exit_of_batch


def _summary(**over):
    base = {"ran": 1, "skipped": 0, "errors": [], "budget_stopped": 0, "probe_failed": [], "unsupported": 0, "cells": 2}
    return {**base, **over}


def _code(summary) -> int | None:
    try:
        _exit_of_batch(summary)
    except SystemExit as exc:
        return exc.code
    return None


@pytest.mark.parametrize(("over", "code"), [
    ({}, None),
    ({"budget_stopped": 1}, 3),  # the finished cells keep their results: inconclusive
    ({"budget_stopped": 1, "errors": [{"infra": False}]}, 1),  # a defect outranks an inconclusive result
    ({"budget_stopped": 1, "probe_failed": ["t1"]}, 1),
    ({"budget_stopped": 1, "errors": [{"infra": True}]}, 5),  # an infrastructure crash outranks both
    ({"budget_stopped": 1, "errors": [{"infra": False}, {"infra": True}]}, 5),
    ({"errors": [{"infra": False}]}, 1),
    ({"probe_failed": ["t1"]}, 1),
    ({"ran": 0, "unsupported": 2}, 1),  # no cell has a result
])
def test_exit_of_a_batch(over, code):
    assert _code(_summary(**over)) == code
