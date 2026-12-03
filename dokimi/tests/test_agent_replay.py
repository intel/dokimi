# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json

from dokimi.agent_run.replay import replay


def test_replay_sklearnex_keeps_ambiguous_archive_rows_only_in_historical_score(tmp_path):
    r2 = tmp_path / "axpilot" / "r2"
    r2.mkdir(parents=True)
    (r2 / "tasks.json").write_text(json.dumps({"skx-fit": {"group": "Core"}}))
    base = {"task": "skx-fit", "agent": "claude", "arm": "assets", "pts": 90, "wall": 1,
            "cost": 0.02, "tok": 17, "ok_c": True, "ok_i": True, "run": "run1"}
    (r2 / "scored2.json").write_text(json.dumps([base, {**base, "wall": 2}, {**base, "run": "run2"}]))

    data = replay(tmp_path, "sklearnex")
    assert [row["repeat"] for row in data["sessions"]] == [1, 3, 2]
    assert [row.get("repeat_identity") for row in data["sessions"]] == ["ambiguous", "ambiguous", None]
    strict, historical = data["usage"][0], data["pilot_usage"][0]
    assert (strict["passes"], strict["coverage"], strict["rubric_coverage"], strict["usage"]) == (1, 1 / 3, 1 / 3, None)
    assert (historical["passes"], historical["usage"], historical["stable_tasks"]) == (3, 10.0, 0)
