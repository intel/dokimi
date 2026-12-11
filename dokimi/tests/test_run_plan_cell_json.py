# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A saved cell file that is cut short, and a plan file nested too deep to read, are refusals or "not this plan",
never a traceback."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from dokimi.files import InputError
from dokimi.runs.rundir import _holds
from dokimi.subjects.run_plan import record_awareness


@pytest.mark.parametrize("text", ['{"answers": [{"question": 1', '{"terminated": '])
def test_awareness_record_refuses_a_truncated_arms_file_naming_it(tmp_path, text):
    path = tmp_path / "arms.v1.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(InputError, match="is not valid JSON") as exc:
        record_awareness(None, "product", [SimpleNamespace(name="cell")], ["arm"], {"cell": path})
    assert str(path) in str(exc.value)


def test_holds_reads_a_plan_file_nested_too_deep_as_not_this_plan(tmp_path):
    path = tmp_path / "plan.v1.json"
    path.write_text("[" * 200_000, encoding="utf-8")  # json raises RecursionError, which is not a ValueError
    assert _holds(path, {"cells": []}) is False


def test_holds_reads_a_truncated_plan_file_as_not_this_plan(tmp_path):
    path = tmp_path / "plan.v1.json"
    path.write_text('{"cells": [', encoding="utf-8")
    assert _holds(path, {"cells": []}) is False
