# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Exercise the host starter-file contract in docs/coding-harnesses.md."""

from dataclasses import replace

import pytest

from dokimi.agent_run.adapters import Route
from dokimi.agent_run.controls import check_controls
from dokimi.agent_run.runner import Agent, Run
from dokimi.files import InputError
from dokimi.harnesses.tasks import load_task
from tests._agent_run_fixtures import _done
from tests._agent_run_fixtures import _posix_agent_launch as _posix_agent_launch
from tests.fast_venv import without_pip


@pytest.fixture
def task(tmp_path):
    root = tmp_path / "task"
    for directory in ("workspace", "controls/good", "controls/wrong"):
        config = root / directory / "config"
        config.mkdir(parents=True)
        (config / "catalog-port.txt").write_text("8123", encoding="utf-8")
    for control, answer in [("good", "maple"), ("wrong", "cedar")]:
        (root / "controls" / control / "answer.txt").write_text(answer, encoding="utf-8")
    (root / "instruction.md").write_text("Use the catalog to find the tree. Leave its configuration file alone.",
                                         encoding="utf-8")
    (root / "task.toml").write_text(
        '[metadata]\nsource = "synthetic"\nusage_group = "Core"\n'
        '[verifier]\nhost_command = ["{python}", "{checker}"]\n'
        'unchanged_files = ["config/catalog-port.txt"]\n', encoding="utf-8",
    )
    (root / "check.py").write_text(
        'import json\nfrom pathlib import Path\n'
        'outage = (Path(__file__).parent.parent / "mock-outage").exists()\n'
        'if outage or Path("config/catalog-port.txt").read_text() != "8123":\n'
        '    print(json.dumps({"verdict": "INCONCLUSIVE"}))\n'
        'else:\n'
        '    print(json.dumps(dict(correct=Path("answer.txt").read_text() == "maple", integrity=True, '
        'no_hallucination=True, process=dict(friction=12, speed=10, efficiency=10, recovery=8, docs=10))))\n',
        encoding="utf-8",
    )
    return load_task(root)


def _change_config(seed, change):
    if change == "edit":
        seed.write_text("8124", encoding="utf-8")
    elif change in {"remove", "directory"}:
        seed.unlink()
        if change == "directory":
            seed.mkdir()
    elif change == "link":
        copy = seed.with_name("copy.txt")
        seed.rename(copy)
        try:
            seed.symlink_to(copy)
        except OSError:
            pytest.skip("this host cannot create a symbolic link")


@pytest.mark.parametrize("change", ["edit", "remove", "directory", "link", "none", "outage"])
def test_host_session_checks_starter_files_before_trusting_a_checker_verdict(task, tmp_path, monkeypatch, change):
    monkeypatch.setenv("TEST_KEY", "fake-credential")

    def execute(argv, *, cwd, **kwargs):
        if argv[0] != "claude":
            return without_pip(argv, cwd=cwd, **kwargs)
        (cwd / "answer.txt").write_text("maple", encoding="utf-8")
        _change_config(cwd / "config/catalog-port.txt", change)
        if change == "outage":
            (tmp_path / "mock-outage").touch()
        return _done(argv, {"type": "result", "result": "DONE", "num_turns": 1})

    result = Run([task], [Agent("claude-code", "m")], Route("litellm", None, "TEST_KEY"), "host", 1,
                 tmp_path / "runs", runner=execute).execute()
    [row] = result["sessions"]
    if change == "none":
        assert row["verdict"] == "PASS" and row["points"] == 100
    elif change == "outage":
        assert row["verdict"] == "INCONCLUSIVE" and row["points"] is None
        assert row["reason"] == "checker reported an unavailable environment"
    else:
        assert row["verdict"] == "FAIL" and row["false_success"] and row["points"] == 0
        assert row["integrity"] is False and "config/catalog-port.txt" in row["reason"]


def test_host_wrong_control_can_demonstrate_a_changed_starter_file(task):
    wrong = task.path / "controls/wrong"
    (wrong / "answer.txt").write_text("maple", encoding="utf-8")
    (wrong / "config/catalog-port.txt").write_text("8124", encoding="utf-8")
    [row] = check_controls([task], "host", runner=without_pip)["tasks"]
    assert (row["status"], row["good"], row["wrong"]) == ("PASS", "PASS", "FAIL")


@pytest.mark.parametrize("paths", ["catalog.txt", [42], ["/config/file"], ["C:/file"], ["../file"],
                                  [r"config\file"], ["config//file"], ["config"], ["missing.txt"]])
def test_host_run_refuses_invalid_starter_file_settings_before_launch(task, tmp_path, monkeypatch, paths):
    monkeypatch.setenv("TEST_KEY", "fake-credential")
    task = replace(task, verifier={**task.verifier, "unchanged_files": paths})
    output = tmp_path / "runs"
    run = Run([task], [Agent("claude-code", "m")], Route("litellm", None, "TEST_KEY"), "host", 1, output,
              runner=lambda *args, **kwargs: pytest.fail("invalid task reached the runner"))
    with pytest.raises(InputError, match=r"verifier\.unchanged_files"):
        run.execute()
    assert not output.exists()
