# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Regression tests for the evidence a skill proposal's holdout uses."""

import pytest

from dokimi.eval import leakgate
from dokimi.external.skill_holdout import _references

TRUTH = "Time travel requires a flux capacitor and enough energy to drive the modified vehicle."
GRADING = "Explain how the auxiliary electric motor supplies current to the backup battery during startup."


@pytest.mark.parametrize("from_topics", [False, True])
def test_holdout_overlap_checks_judge_ground_truth_alongside_grading(from_topics):
    question = {
        "id": "q1", "question": "What enables time travel?",
        "grading": {"checks": [{"type": "judge", "reference": GRADING}]},
        **({"expected_topics": [TRUTH]} if from_topics else {"ground_truth_chunk": TRUTH}),
    }
    prepared = _references(question, from_topics)
    for reference in (TRUTH, GRADING):
        assert leakgate.run({"SKILL.md": reference}, [prepared])["status"] == leakgate.BLOCKED
    assert len(question["grading"]["checks"]) == 1
