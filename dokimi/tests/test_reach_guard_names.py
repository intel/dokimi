# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`check_ancestors` refuses a workspace under each guidance file name a harness loads by convention."""

from __future__ import annotations

import pytest

from dokimi.repos.reach_guard import ReachError, check_ancestors


@pytest.mark.parametrize("name", [
    "CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.md", "AGENTS.md", "AGENT.md",
    "GEMINI.md", ".cursorrules", ".github/copilot-instructions.md",
])
def test_a_guidance_file_above_the_workspace_is_refused_by_name(tmp_path, name):
    guidance = tmp_path / name
    guidance.parent.mkdir(parents=True, exist_ok=True)
    guidance.write_text("rules\n", encoding="utf-8")
    workspace = tmp_path / "w"
    workspace.mkdir()
    with pytest.raises(ReachError, match="would leak into every scenario") as err:
        check_ancestors(workspace)
    assert str(guidance.resolve()) in str(err.value)


def test_a_workspace_with_no_guidance_above_it_is_accepted(tmp_path):
    workspace = tmp_path / "w"
    workspace.mkdir()
    check_ancestors(workspace, names=("NOT-A-GUIDANCE-FILE.md",))
