# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval judge wording --answers` with no usable answers exits 2 naming the file, before any judge (#1621).

`eval judge validate` turned `NoUsablePairs` into an input refusal; `wording` let it out as a traceback (exit 5).
"""

from __future__ import annotations

import json

import pytest

from dokimi.cli import build_parser
from tests.cli_refusal import refusal

REASON = "No usable answers found"


@pytest.fixture
def judge_built(monkeypatch):
    """The judges built during the test: a refusal builds none."""
    from dokimi.eval import judge as judge_mod

    built: list[dict] = []

    class RecordingJudge:
        def __init__(self, **kwargs):
            built.append(kwargs)

    monkeypatch.setattr(judge_mod, "Judge", RecordingJudge)
    return built


@pytest.mark.parametrize("content", [
    pytest.param([], id="empty-list"),
    pytest.param([{"question_id": "Q1"}], id="list-of-objects-without-answers"),
    pytest.param({"baseline_arm": "baseline", "arms": ["baseline", "skill"],
                  "answers": [{"question_id": "Q1", "question_text": "q?",
                               "arms": {"baseline": {"answer": "b"}, "skill": {"answer": "s"}}}]},
                 id="answers-shorter-than-the-minimum"),
])
def test_an_answers_file_with_no_usable_pairs_is_refused_with_its_path(tmp_path, judge_built, content):
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps(content), encoding="utf-8")
    with refusal() as outcome:
        args = build_parser().parse_args(["eval", "judge", "wording", "--answers", str(answers)])
        args.func(args)
    assert outcome.code == 2 and "Traceback" not in outcome.err
    assert outcome.err.startswith(f"Error: {answers}: {REASON}") and "question_id" in outcome.err
    assert judge_built == []
