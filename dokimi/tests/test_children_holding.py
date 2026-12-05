# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1507: ``children_holding`` lists ``<child>/<name>`` as ``glob`` did, a link included, and raises what it cannot look up."""

from __future__ import annotations

import os

import pytest

from dokimi.cli import build_parser
from dokimi.digest_entries import children_holding
from tests.cli_refusal import refusal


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
    assert _names(tmp_path, children_holding(tmp_path, "*", "result.json")) == sorted(
        str(p.relative_to(tmp_path)) for p in tmp_path.glob("*/result.json"))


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
