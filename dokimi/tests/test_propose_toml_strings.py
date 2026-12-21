# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval tasks propose` writes a task.toml that parses back to the group and the need id it was given (#1675)."""

from __future__ import annotations

import re
import tomllib

import pytest

from dokimi.agent_run.authoring import propose
from dokimi.agent_run.scoring import GROUP_WEIGHTS
from dokimi.files import InputError


def _graph(node_id: str = "n1") -> dict:
    return {"artifact_name": "f", "nodes": [{"id": node_id, "text": "t", "path_class": "core"}]}


@pytest.mark.parametrize("group", ['a"b', "a\\b", "a\nb", "a\tb", "a\x7fb", "a\U0001F600b", ""])
def test_a_group_that_is_not_a_usage_group_is_refused_before_anything_is_written(tmp_path, group):
    """runner.py `_validate_task` accepts only the keys of GROUP_WEIGHTS; propose names them (#1675)."""
    with pytest.raises(InputError, match=re.escape("use one of " + ", ".join(GROUP_WEIGHTS.keys()))):
        propose(_graph(), [], tmp_path / "drafts", group)
    assert not (tmp_path / "drafts").exists()


@pytest.mark.parametrize("node_id", ['a"b', "a\\b", "a\nb", "a\tb", "a\x7fb", "a\U0001F600b", "a\x00b"])
def test_a_need_id_is_returned_as_is_and_the_task_toml_still_parses(tmp_path, node_id):
    """The need id stays in the draft's return value; task.toml carries no need (the coverage map holds it)."""
    drafts = propose(_graph(node_id), [], tmp_path / "drafts", "Core")
    assert drafts[0]["need"] == node_id
    parsed = tomllib.loads((tmp_path / "drafts" / "usage-001" / "task.toml").read_text(encoding="utf-8"))
    assert parsed["metadata"] == {"source": "synthetic", "usage_group": "Core"}
