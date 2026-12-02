# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1387: a ``defaults.skills`` glob that must list a directory it cannot is a ConfigError, not a smaller list."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from dokimi.repo_config import ConfigError, load_repo_config

HEADER = "schema_version: dokimi_config.v1\n"


def _repo(root: Path, skills: str) -> Path:
    files = {".dokimi/config.yaml": f"{HEADER}defaults:\n  skills: {skills}\n", "skills/b/SKILL.md": "b\n", "packs/a/SKILL.md": "a\n"}
    (root / ".git").mkdir(parents=True)
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root.resolve()


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root lists a mode 111 directory")
@pytest.mark.parametrize("skills", ["['skills/*', 'packs/*']", "['skills/*', 'packs/a']"])
@pytest.mark.parametrize("hashes", [False, True])
def test_a_skills_glob_directory_that_cannot_be_listed_is_a_config_error(tmp_path: Path, skills: str, hashes: bool):
    root = _repo(tmp_path / "repo", skills)
    assert [s.path for s in load_repo_config(root).subjects(hashes=hashes)] == ["packs/a", "skills/b"]
    (root / "packs").chmod(0o111)
    try:
        with pytest.raises(ConfigError, match=r"cannot read .*packs"):
            load_repo_config(root).subjects(hashes=hashes)
    finally:
        (root / "packs").chmod(0o755)
