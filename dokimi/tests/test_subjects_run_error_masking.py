# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A `subjects run` whose matrix stops with an error reports that error, even if recording fails too."""

from __future__ import annotations

import types

import pytest

import dokimi.commands.arms
import dokimi.commands.subjects as subjects
import dokimi.eval.cells
import dokimi.runs.arms_plan
import dokimi.subjects.loader
import dokimi.subjects.run_plan
from dokimi.files import InputError


def _run_one_product(
    tmp_path,
    monkeypatch,
    recorded: list[str],
    *,
    matrix_error: BaseException | None,
    record_error: BaseException | None = None,
) -> None:
    """Run `_run_subject` for one product: its matrix raises `matrix_error` (or returns), and its
    `record_matrix` raises `record_error` (or returns). Each recorded product goes into `recorded`."""

    def run_matrix(config, **kwargs):
        if matrix_error is not None:
            raise matrix_error

    def record_matrix(run, product, cells, arms, saved, **kwargs):
        recorded.append(product)
        if record_error is not None:
            raise record_error

    monkeypatch.setattr(dokimi.commands.arms, "run_matrix", run_matrix)
    monkeypatch.setattr(dokimi.commands.arms, "run_config_from_args", lambda *a, **k: None)
    monkeypatch.setattr(dokimi.eval.cells, "load_matrix_cells", lambda path: [])
    monkeypatch.setattr(dokimi.subjects.loader, "awareness_arm_specs", lambda descriptor: [])
    monkeypatch.setattr(dokimi.subjects.run_plan, "subject_plan", lambda *a, **k: {})
    monkeypatch.setattr(dokimi.runs.arms_plan, "record_matrix", record_matrix)
    monkeypatch.setattr(subjects, "_matrix_config_for_run", lambda descriptor, args: {})
    monkeypatch.setattr(subjects, "_awareness_arm_names", lambda specs, args: [])
    monkeypatch.setattr(subjects, "_planned_work", lambda args, tasks: None)

    class Run:
        path = tmp_path

        def write_plan(self, plan):
            pass

        def add_artifact(self, kind, path):
            pass

    descriptor = types.SimpleNamespace(suite=types.SimpleNamespace(products=["prod"]))
    args = types.SimpleNamespace(judge=False, no_plugin_deltas=False)
    subjects._run_subject(
        Run(),
        descriptor,
        args,
        baseline_arm="base",
        questions=["q.json"],
        work_tasks=[],
        novelty=([], []),
    )


def test_a_matrix_error_is_raised_when_recording_the_product_also_fails(
    tmp_path, monkeypatch, capsys
):
    with pytest.raises(ValueError, match="matrix boom") as info:
        _run_one_product(
            tmp_path,
            monkeypatch,
            [],
            matrix_error=ValueError("matrix boom"),
            record_error=RuntimeError("record boom"),
        )
    assert any("record boom" in note for note in info.value.__notes__)
    assert "record boom" in capsys.readouterr().err  # a CLI that prints no traceback still shows it


def test_an_input_error_is_raised_and_the_recording_failure_is_printed(
    tmp_path, monkeypatch, capsys
):
    with pytest.raises(InputError, match="matrix input refused"):
        _run_one_product(
            tmp_path,
            monkeypatch,
            [],
            matrix_error=InputError("matrix input refused"),
            record_error=RuntimeError("record boom"),
        )
    assert "record boom" in capsys.readouterr().err


def test_a_stop_is_raised_and_the_product_is_still_recorded(tmp_path, monkeypatch):
    recorded: list[str] = []
    with pytest.raises(KeyboardInterrupt):
        _run_one_product(tmp_path, monkeypatch, recorded, matrix_error=KeyboardInterrupt())
    assert recorded == ["prod"]


def test_a_recording_error_is_raised_when_the_matrix_finishes(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError, match="record boom"):
        _run_one_product(
            tmp_path, monkeypatch, [], matrix_error=None, record_error=RuntimeError("record boom")
        )


@pytest.mark.parametrize("write_error", [OSError("stderr is unwritable"), ValueError("stderr is closed")])
def test_a_stop_survives_an_unwritable_recording_diagnostic(tmp_path, monkeypatch, write_error):
    class ClosedStream:
        def write(self, text: str) -> int:
            raise write_error

    stopped = KeyboardInterrupt()
    with monkeypatch.context() as patch:
        patch.setattr(subjects.sys, "stderr", ClosedStream())
        with pytest.raises(KeyboardInterrupt) as info:
            _run_one_product(
                tmp_path, patch, [], matrix_error=stopped, record_error=RuntimeError("record boom"),
            )
    assert info.value is stopped
    assert any("record boom" in note for note in info.value.__notes__)
