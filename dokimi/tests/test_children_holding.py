# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1507: ``children_holding`` lists ``<child>/<name>`` as ``glob`` did, a link included, and raises what it cannot look up."""

from __future__ import annotations

import os

import pytest

from dokimi.cli import build_parser
from dokimi.digest_entries import children_holding, unlistable_message
from tests.cli_refusal import refusal
from tests.unlistable_dir import unsearchable


def _names(root, hits):
    return [str(p.relative_to(root)) for p in hits]


def test_a_dangling_or_looping_leaf_link_is_a_hit_like_the_glob_found_it(tmp_path):
    for child in ("dangling", "loop", "file", "dir"):
        (tmp_path / child).mkdir()
    os.symlink("nowhere", tmp_path / "dangling" / "result.json")
    os.symlink("result.json", tmp_path / "loop" / "result.json")
    (tmp_path / "file" / "result.json").write_text("{}")
    (tmp_path / "dir" / "result.json").mkdir()
    assert _names(tmp_path, children_holding(tmp_path, "*", "result.json")) == [
        "dangling/result.json", "dir/result.json", "file/result.json", "loop/result.json"]
    # Path.glob leaves a dangling or looping link out on some Pythons, so it is checked only for what it finds
    assert set(_names(tmp_path, tmp_path.glob("*/result.json"))) <= set(_names(tmp_path, children_holding(tmp_path, "*", "result.json")))


def test_an_absent_name_a_child_that_is_no_directory_and_a_missing_root_are_no_hit(tmp_path):
    (tmp_path / "empty").mkdir()
    (tmp_path / "plain").write_text("not a directory")
    assert children_holding(tmp_path, "*", "result.json") == []
    assert children_holding(tmp_path / "missing", "*", "result.json") == []


def test_a_child_that_is_a_link_loop_is_no_hit_as_for_the_glob(tmp_path):
    os.symlink("loop", tmp_path / "loop")
    assert children_holding(tmp_path, "*", "result.json") == []
    assert list(tmp_path.glob("*/result.json")) == []


def test_a_child_that_cannot_be_searched_raises(tmp_path):
    child = tmp_path / "cell1"
    child.mkdir()
    (child / "result.json").write_text("{}")
    child.chmod(0)
    try:
        try:
            os.stat(child / "result.json")
        except PermissionError:
            with pytest.raises(PermissionError):
                children_holding(tmp_path, "*", "result.json")
        else:
            pytest.skip("this process searches a mode 0 directory (root)")
    finally:
        child.chmod(0o700)


def test_a_batch_directory_that_cannot_be_searched_is_refused_naming_it_on_every_python(tmp_path):
    from dokimi.repos.report import CellFileError, load_cells

    batch = tmp_path / "b1"
    batch.mkdir()
    batch.chmod(0)
    try:
        try:
            os.stat(batch / "_eval")
        except PermissionError:
            with pytest.raises(CellFileError, match=f"cannot list {batch}: Permission denied"):
                load_cells(batch)
        else:
            pytest.skip("this process searches a mode 0 directory (root)")
    finally:
        batch.chmod(0o700)


@pytest.mark.parametrize("link",["nowhere", "result.json"], ids=["dangling", "looping"])
def test_report_reads_a_leaf_link_it_cannot_follow_and_refuses_it_naming_the_file(tmp_path, capsys, link):
    cell = tmp_path / "b1" / "t__a__m__r1"
    cell.mkdir(parents=True)
    os.symlink(link, cell / "result.json")
    with refusal() as exc:
        args = build_parser().parse_args(["repo", "report", str(tmp_path / "b1")])
        args.func(args)
    assert exc.code == 2
    assert f"cannot read {cell / 'result.json'}" in capsys.readouterr().err


def _cell(root, name):
    cell = root / name
    cell.mkdir(parents=True)
    (cell / "result.json").write_text("{}")
    return cell


def test_a_child_the_caller_does_not_use_that_cannot_be_searched_is_no_hit(tmp_path):
    keep, shut = _cell(tmp_path, "keep"), _cell(tmp_path, "shut")
    with unsearchable(shut):
        assert children_holding(tmp_path, "*", "result.json", checked=lambda name: name != "shut") == [keep / "result.json"]
        with pytest.raises(PermissionError):
            children_holding(tmp_path, "*", "result.json", checked=lambda name: True)
        with pytest.raises(PermissionError):
            children_holding(tmp_path, "*", "result.json")


def test_the_unlistable_message_names_the_directory_that_failed_and_a_bare_error_by_its_text(tmp_path):
    batch = tmp_path / "b"
    batch_error = PermissionError(13, "Permission denied", str(batch))
    cell_error = PermissionError(13, "Permission denied", str(batch / "cell2" / "result.json"))
    assert unlistable_message(batch, batch_error) == f"cannot list {batch}: Permission denied"
    assert unlistable_message(batch, cell_error) == f"cannot list {batch / 'cell2'}: Permission denied"
    assert unlistable_message(batch, OSError("boom")) == f"cannot list {batch}: boom"


def test_a_cell_that_cannot_be_searched_is_named_not_the_batch_that_lists_fine(tmp_path):
    from dokimi.repos.report import CellFileError, load_cells

    batch = tmp_path / "b1"
    _cell(batch, "cell1")
    shut = _cell(batch, "cell2")
    with unsearchable(shut), pytest.raises(CellFileError) as err:
        load_cells(batch)
    assert str(err.value) == f"cannot list {shut}: Permission denied"


def test_an_authoring_task_that_cannot_be_searched_is_named_not_the_out_directory(tmp_path):
    from dokimi.repos.errors import PrepError
    from dokimi.repos.replay.authoring import tasks_by_pr

    shut = _cell(tmp_path, "authoring_pr2")
    with unsearchable(shut), pytest.raises(PrepError) as err:
        tasks_by_pr(tmp_path)
    assert str(err.value) == f"cannot list {shut}: Permission denied"


def test_a_cell_a_force_run_replaces_is_not_searched_by_the_execution_check(tmp_path):
    from dokimi.repos.batch_ledger import ExecutionMismatch, check_batch_executions

    batch = tmp_path / "b"
    _cell(batch, "kept")
    (batch / "kept" / "result.json").write_text('{"execution": {"id": "mine"}}')
    shut = _cell(batch, "replaced")
    with unsearchable(shut):
        check_batch_executions(batch, {"mine"}, {"replaced"})
        with pytest.raises(ExecutionMismatch) as err:
            check_batch_executions(batch, {"mine"}, {"kept"})
        with pytest.raises(ExecutionMismatch):
            check_batch_executions(batch, {"mine"})
    assert f"cannot list {shut}: Permission denied" in str(err.value)


def test_a_sibling_task_the_run_does_not_select_that_cannot_be_searched_does_not_block_the_selected_one(tmp_path):
    from types import SimpleNamespace

    from dokimi.repos.workspace import PrepError, load_tasks

    for name in ("wanted", "other"):
        (tmp_path / "tasks" / name).mkdir(parents=True)
        (tmp_path / "tasks" / name / "task.json").write_text("{}")
    manifest = SimpleNamespace(tasks="ev/tasks", run_paths=lambda: ("ev", "ev/tasks"))
    with unsearchable(tmp_path / "tasks" / "other"):
        assert [t.id for t in load_tasks(tmp_path, manifest, ["wanted"], check_keys=False)] == ["wanted"]
        with pytest.raises(PrepError) as err:
            load_tasks(tmp_path, manifest, ["other"], check_keys=False)
        with pytest.raises(PrepError, match="cannot list"):
            load_tasks(tmp_path, manifest, check_keys=False)
    assert str(err.value).startswith(f"cannot list {tmp_path / 'tasks' / 'other'}: Permission denied")
