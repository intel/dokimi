# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1626: a pilot archive whose runs folder cannot be listed is an input error naming it, not no sessions."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.agent_run.replay import replay
from dokimi.files import InputError
from tests.unlistable_dir import unlistable, unsearchable


def _archive(tmp_path: Path) -> Path:
    tkm = tmp_path / "tkm"
    run = tkm / "runs" / "r1"
    run.mkdir(parents=True)
    (tkm / "tasks.py").write_text('T = {"fit": dict(group="Core", card="sdk")}\n')
    (run / "session.json").write_text(json.dumps({"task": "fit", "agent": "codex", "model": "m", "run": "0",
                                                  "check": {"correct": True, "integrity": True}, "claimed": True,
                                                  "wall_s": 1, "tokens_in": 5, "tokens_out": 3}))
    return tmp_path


def test_a_pilot_runs_folder_that_cannot_be_listed_is_an_input_error_naming_it(tmp_path):
    folder = _archive(tmp_path)
    assert [row["verdict"] for row in replay(folder, "toolkit-manager")["sessions"]] == ["PASS", "INCONCLUSIVE", "INCONCLUSIVE"]
    with unlistable(folder / "tkm" / "runs"), pytest.raises(InputError, match="cannot read the toolkit-manager pilot archive") as err:
        replay(folder, "toolkit-manager")
    assert isinstance(err.value.__cause__, ValueError)
    assert str(err.value.__cause__).startswith(f"cannot list {folder / 'tkm' / 'runs'}: ")


def test_a_pilot_run_folder_that_cannot_be_searched_beside_a_readable_one_refuses_the_archive(tmp_path):
    folder = _archive(tmp_path)
    (folder / "tkm" / "runs" / "r2").mkdir()
    with unsearchable(folder / "tkm" / "runs" / "r2"), pytest.raises(InputError, match="cannot read the toolkit-manager pilot archive") as err:
        replay(folder, "toolkit-manager")
    assert isinstance(err.value.__cause__, ValueError)
    assert str(err.value.__cause__).startswith(f"cannot list {folder / 'tkm' / 'runs' / 'r2'}: ")


def test_a_pilot_archive_without_a_runs_folder_has_no_sessions(tmp_path):
    folder = _archive(tmp_path)
    (folder / "tkm" / "runs" / "r1" / "session.json").unlink()
    (folder / "tkm" / "runs" / "r1").rmdir()
    (folder / "tkm" / "runs").rmdir()
    with pytest.raises(InputError, match="cannot read the toolkit-manager pilot archive") as err:
        replay(folder, "toolkit-manager")
    assert str(err.value.__cause__) == "no eligible pilot sessions"


@pytest.mark.parametrize("entry", ["directory", "dangling link"])
def test_a_pilot_session_entry_that_cannot_be_read_refuses_the_archive(tmp_path, entry):
    folder = _archive(tmp_path)
    bad = folder / "tkm" / "runs" / "r2" / "session.json"
    bad.parent.mkdir()
    if entry == "directory":
        bad.mkdir()
    else:
        bad.symlink_to(folder / "gone.json")
    with pytest.raises(InputError, match="cannot read the toolkit-manager pilot archive") as err:
        replay(folder, "toolkit-manager")
    assert isinstance(err.value.__cause__, (IsADirectoryError, FileNotFoundError))
