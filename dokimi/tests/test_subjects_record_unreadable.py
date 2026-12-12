# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Recording a product whose saved cell file cannot be stat'ed or read is a refusal that names the file, not a traceback."""

from __future__ import annotations

import types
from pathlib import Path

import pytest

import dokimi.commands.subjects as subjects
import dokimi.runs.arms_plan
from dokimi.artifacts import safe_file_name
from dokimi.commands import arms_rundir
from dokimi.files import InputError


@pytest.mark.parametrize("failing", ["stat", "open"])
def test_an_unreadable_cell_file_is_an_input_error_naming_it(tmp_path, monkeypatch, failing):
    product_dir = tmp_path / "prod"
    cell_file = product_dir / "cells" / f"{safe_file_name('c1')}.json"
    cell_file.parent.mkdir(parents=True)
    cell_file.write_text("{}", encoding="utf-8")
    real_stat = Path.stat
    real_open = Path.open
    recorded: list[tuple] = []

    def stat(self, *args, **kwargs):  # a parent directory the user cannot search makes stat raise EACCES
        if self == cell_file and failing == "stat":
            raise PermissionError(13, "Permission denied")
        return real_stat(self, *args, **kwargs)

    def open_(self, *args, **kwargs):  # a file mode 000 can be stat'ed but not read
        if self == cell_file and failing == "open":
            raise PermissionError(13, "Permission denied")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(Path, "open", open_)
    monkeypatch.setattr(
        dokimi.runs.arms_plan, "record_matrix", lambda *args, **kwargs: recorded.append(args)
    )
    run = types.SimpleNamespace(add_artifact=lambda *args: recorded.append(args))

    with pytest.raises(InputError, match="cannot read .*c1.*Permission denied") as info:
        subjects._record_product(
            run, "prod", [types.SimpleNamespace(name="c1")], [], product_dir
        )
    assert str(cell_file) in str(info.value)
    assert recorded == []  # refused before run.json is written for the product


def test_only_regular_cell_files_are_saved(tmp_path):
    cell = tmp_path / "cell.json"
    assert not arms_rundir._is_saved(cell)
    assert not arms_rundir._is_saved(tmp_path)
    cell.write_text("{}", encoding="utf-8")
    assert arms_rundir._is_saved(cell)
    assert not arms_rundir._is_saved(cell / "missing.json")


@pytest.mark.parametrize(("content", "reason"), [(b"{trunc", "is not valid JSON"), (b"\xff{}", "is not UTF-8 text")])
def test_a_cell_file_that_is_not_json_is_an_input_error_naming_it(tmp_path, monkeypatch, content, reason):
    product_dir = tmp_path / "prod"
    cell_file = product_dir / "cells" / f"{safe_file_name('c1')}.json"
    cell_file.parent.mkdir(parents=True)
    cell_file.write_bytes(content)
    recorded: list[tuple] = []
    monkeypatch.setattr(
        dokimi.runs.arms_plan, "record_matrix", lambda *args, **kwargs: recorded.append(args)
    )
    run = types.SimpleNamespace(add_artifact=lambda *args: recorded.append(args))

    with pytest.raises(InputError, match=reason) as info:
        subjects._record_product(
            run, "prod", [types.SimpleNamespace(name="c1")], [], product_dir
        )
    assert str(cell_file) in str(info.value)
    assert recorded == []  # refused before run.json is written for the product
