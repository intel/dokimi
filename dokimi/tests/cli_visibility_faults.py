# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Fixtures for standalone visibility CLI path faults."""

import json
from pathlib import Path

from dokimi.visibility_score import decision_bindings

_FIXTURES = Path(__file__).parent / "fixtures" / "artifacts"
_QUESTIONS = (_FIXTURES / "visibility_questions.v1.json").read_text(encoding="utf-8")
_INTENTS = (_FIXTURES / "visibility_intents.v1.json").read_text(encoding="utf-8").replace('"Demo"', '"demo"')

ROLES = {
    ("visibility review", "--checkpoint"): "dir-writer",
    ("visibility review-questions", "--checkpoint"): "dir-writer",
    ("visibility review-questions", "--export-decisions"): "file-writer",
}

GOOD_CONTENT = {
    ("visibility review-questions", "questions"): _QUESTIONS,
    ("visibility review-questions", "--intents"): _INTENTS,
    ("visibility review-sheet", "--questions"): _QUESTIONS,
    ("visibility review-sheet", "--intents"): _INTENTS,
    ("visibility score", "--questions"): _QUESTIONS,
    ("visibility score", "--intents"): _INTENTS,
    ("visibility score", "--decisions"): "\n".join(
        json.dumps({**row, "status": "no_match", "intent_id": None, "reviewer": {"kind": "human", "id": "reviewer"}})
        for row in decision_bindings(json.loads(_QUESTIONS), json.loads(_INTENTS))
    ),
}

REPLY = '{"intent_id":null,"realistic":true,"grounding":"unknown","valid_control":null,"reason":"Unmapped"}'
