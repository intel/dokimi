# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""skill-reach writes the profile's config files into the config directory of each scenario (#1780)."""

from __future__ import annotations

from pathlib import Path

from tests.test_skill_reach import _edit_profile, _no_host_guard  # noqa: F401  (the autouse fixture)

from dokimi.repos.harness_profile import load_profile
from dokimi.repos.runner import SUPPORT_HOST
from dokimi.repos.skill_reach import load_catalogue, run_skill_reach


def test_a_scenario_writes_the_profile_config_files_into_its_config_dir(tmp_path):
    profile = load_profile(str(_edit_profile(
        tmp_path, "cfg.yaml", config_files={"provider.toml": "dir={config_dir} support={support_dir}"})))
    work = tmp_path / "work"
    work.mkdir()
    payload = run_skill_reach(profile=profile, model="m", out_dir=tmp_path / "out", salt="s", timeout_s=60,
                              cases=[c for c in load_catalogue() if c.id == "project-client"], work_dir=work, keep=True)
    config = Path(payload["workspace"]) / "cfg"
    assert (config / "provider.toml").read_text(encoding="utf-8") == (
        f"dir={config.as_posix()} support={SUPPORT_HOST.as_posix()}")
