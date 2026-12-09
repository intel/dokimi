# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A ``--work-dir`` whose name is not UTF-8 cannot go into a profile's config file: exit 2, before any spend (#1652).

``HarnessProfile.write_config`` fills ``{config_dir}`` with the run's config directory, so a directory name with a
byte that is not UTF-8 puts a lone surrogate into the file's text, which the profile's load-time check (#1617) could
not see. docs/repo-evaluation-contract.md, the profile-refusal sentence, says what the run refuses.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from dokimi.files import InputError
from dokimi.repos.harness_profile import ConfigDirError, ProfileError, load_profile
from dokimi.repos.sign_in import SKIP_ENV

pytestmark = pytest.mark.skipif(os.name == "nt", reason="a directory name that is not UTF-8 needs a POSIX file system")

CLI = Path(__file__).resolve().parent.parent / "cli.py"
REFUSAL = "config_files/x.json holds {config_dir}, '"
ADVICE = "which is not valid UTF-8 text (a lone surrogate): pass a --work-dir whose name is valid UTF-8"


def _profile(tmp_path: Path, config_files: str | None) -> Path:
    """The claude-code profile; with ``config_files`` its config_files block is replaced by that one value."""
    text = Path(load_profile("claude-code").path).read_text(encoding="utf-8")
    if config_files is not None:
        block = f"config_files:\n  x.json: {config_files}\n"
        text = re.sub(r"config_files:\n.*?(?=# Hosts the agent)", lambda _: block, text, flags=re.S)
    path = tmp_path / "p.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _fake_bin(tmp_path: Path) -> Path:
    """Prints a version and records the arguments of every call in ``calls``: a sign-in call is one more line."""
    path = tmp_path / "fakebin"
    log = tmp_path / "log dir" / "calls"  # a space in the path: the script must quote it
    log.parent.mkdir(exist_ok=True)
    path.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> {shlex.quote(str(log))}\necho 1.2.3\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _calls(tmp_path: Path) -> list[str]:
    log = tmp_path / "log dir" / "calls"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def _work_dir(tmp_path: Path, name: bytes) -> str:
    work = os.path.join(os.fsencode(tmp_path), name)
    os.mkdir(work)
    return os.fsdecode(work)


def _env() -> dict[str, str]:
    """The sign-in preflight is on: the test session sets DOKIMI_NO_PREFLIGHT, and the refusal comes before the call."""
    return {k: v for k, v in os.environ.items() if k != SKIP_ENV}


def _reach(tmp_path: Path, profile: Path, work: str, *extra: str) -> subprocess.CompletedProcess:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / "AGENTS.md").write_text("# Guide\n", encoding="utf-8")
    argv = [sys.executable, str(CLI), "repo", "reach", str(repo), "--harness", str(profile), "--model", "m",
            "--bin", str(_fake_bin(tmp_path)), "--work-dir", work, "--out-dir", str(tmp_path / "out"), *extra]
    return subprocess.run(argv, capture_output=True, check=False, env=_env())


def _skill_reach(tmp_path: Path, profile: Path, work: str, *extra: str) -> subprocess.CompletedProcess:
    argv = [sys.executable, str(CLI), "repo", "skill-reach", "--harness", str(profile), "--model", "m",
            "--bin", str(_fake_bin(tmp_path)), "--work-dir", work, "--out-dir", str(tmp_path / "out"),
            "--only", "project-client", *extra]
    return subprocess.run(argv, capture_output=True, check=False, env=_env())


def _refused(proc: subprocess.CompletedProcess, tmp_path: Path, work: str) -> None:
    err = proc.stderr.decode("utf-8", "replace")
    assert proc.returncode == 2, err
    assert "Traceback" not in err
    assert f"Error: {tmp_path / 'p.yaml'}: {REFUSAL}" in err
    assert "w\\udcff" in err and ADVICE in err  # the directory is shown escaped: the message can be written
    assert _calls(tmp_path) == ["--version"]  # the version command ran; no sign-in call, no scenario
    assert os.listdir(work) == []  # the run's own directory under --work-dir is removed again


def test_repo_reach_exits_2_before_the_sign_in_call_when_the_work_dir_is_not_utf8(tmp_path):
    """The issue's repro: exit 5 and a UnicodeEncodeError traceback on main."""
    work = _work_dir(tmp_path, b"w\xff")
    _refused(_reach(tmp_path, _profile(tmp_path, '"{config_dir}"'), work), tmp_path, work)


def test_repo_reach_without_the_preflight_refuses_before_the_first_scenario(tmp_path):
    """--no-preflight skips the sign-in call, so the write of the first scenario's config files is the refusal."""
    work = _work_dir(tmp_path, b"w\xff")
    _refused(_reach(tmp_path, _profile(tmp_path, '"{config_dir}"'), work, "--no-preflight"), tmp_path, work)


def test_skill_reach_exits_2_before_the_sign_in_call_when_the_work_dir_is_not_utf8(tmp_path):
    work = _work_dir(tmp_path, b"w\xff")
    _refused(_skill_reach(tmp_path, _profile(tmp_path, '"{config_dir}"'), work), tmp_path, work)


@pytest.mark.parametrize("run", [_reach, _skill_reach], ids=["repo-reach", "skill-reach"])
def test_a_work_dir_that_is_not_utf8_runs_with_a_profile_that_has_no_placeholder(tmp_path, run):
    """Every built-in profile: no placeholder in config_files, so the directory name is not written anywhere."""
    work = _work_dir(tmp_path, b"w\xff")
    proc = run(tmp_path, _profile(tmp_path, None), work)
    err = proc.stderr.decode("utf-8", "replace")
    assert proc.returncode == 1, err  # the fake binary answers nothing: the scenario is an error row, as in a run
    assert "Traceback" not in err and "UTF-8" not in err
    assert len(_calls(tmp_path)) >= 3  # the version command, the sign-in call and the scenario


@pytest.mark.parametrize("run", [_reach, _skill_reach], ids=["repo-reach", "skill-reach"])
def test_a_utf8_work_dir_runs_with_a_profile_that_puts_the_config_dir_in_a_config_file(tmp_path, run):
    work = _work_dir(tmp_path, "wé".encode())
    proc = run(tmp_path, _profile(tmp_path, '"{config_dir}"'), work)
    err = proc.stderr.decode("utf-8", "replace")
    assert proc.returncode == 1, err
    assert "Traceback" not in err and "UTF-8" not in err
    assert len(_calls(tmp_path)) >= 3


def test_write_config_names_the_file_and_the_placeholder_and_leaves_no_file(tmp_path):
    profile = load_profile(_profile(tmp_path, '"dir={config_dir}"'))
    config = tmp_path / "cfg"
    with pytest.raises(ConfigDirError) as raised:
        profile.write_config(config, {"config_dir": "/w\udcff/cfg", "support_dir": "/support"})
    assert isinstance(raised.value, InputError) and not isinstance(raised.value, ProfileError)
    assert str(raised.value) == (f"{profile.path}: config_files/x.json holds {{config_dir}}, '/w\\udcff/cfg', {ADVICE}")
    assert list(config.iterdir()) == []  # no empty file where the write began


def test_write_config_refuses_only_a_value_the_file_names(tmp_path):
    """A lone surrogate in a value the file does not use cannot reach it."""
    profile = load_profile(_profile(tmp_path, '"{support_dir}"'))
    assert profile.write_config(tmp_path / "cfg", {"config_dir": "/w\udcff", "support_dir": "/support"}) == ["x.json"]
    assert (tmp_path / "cfg" / "x.json").read_text(encoding="utf-8") == "/support"
    with pytest.raises(ConfigDirError, match=r"holds \{support_dir\}, '/s\\udcff'.*support directory is under") as raised:
        profile.write_config(tmp_path / "cfg2", {"config_dir": "/w", "support_dir": "/s\udcff"})
    assert "--work-dir" not in str(raised.value)  # the work dir is not what to change


def test_write_config_writes_a_utf8_config_dir_as_before(tmp_path):
    profile = load_profile(_profile(tmp_path, '"{config_dir}"'))
    profile.write_config(tmp_path / "cfg", {"config_dir": "/wé/cfg", "support_dir": "/support"})
    assert (tmp_path / "cfg" / "x.json").read_bytes() == "/wé/cfg".encode()
