# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Whether a folder of a skill is a skill of its own, so the walks of the enclosing skill leave it alone."""

from __future__ import annotations

from pathlib import Path


def holds_skill_md(folder: Path) -> bool:
    """Whether ``folder`` holds a ``SKILL.md`` file of its own (a symlink to one counts): another skill, whose files
    are that skill's.

    A directory named ``SKILL.md`` is not one (the walks read it as a folder). A folder the walk cannot stat holds none.
    """
    try:
        return (folder / "SKILL.md").is_file()
    except OSError:  # e.g. EACCES on a folder without search permission: the walk must not stop on it
        return False
