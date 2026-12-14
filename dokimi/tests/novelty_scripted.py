# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Scripted model fakes shared by the novelty tests. Not a test module: tests import these names from here."""

from __future__ import annotations

import json
import re

from dokimi.metrics.usage import UsageRecord
from dokimi.novelty.client import LLMClient, SpendCap


SKILL = """\
---
name: accel-tuning
description: Configure the accelerator for training runs
---

# Accelerator tuning

Enable the accelerator with `--accel`. Do not enable it on driver 1.0.

## Background

The project began as a research prototype with many contributors.
"""

_ATOMS = [
    {
        "statement": "The --accel flag enables the accelerator.",
        "question": "Which flag enables the accelerator?",
        "answer": "--accel",
        "kind": "proposition",
        "tags": ["procedural"],
        "span_ids": ["s0002"],
    },
    {
        "statement": "The accelerator must not be enabled on driver 1.0.",
        "question": "May the accelerator be enabled on driver 1.0?",
        "answer": "No.",
        "kind": "contract",
        "tags": ["negative_constraint", "version_bound"],
        "span_ids": ["s0003"],
    },
]

_GRAPH = {
    "nodes": [
        {"id": "n1", "text": "turn the accelerator on", "type": "action", "path_class": "core"},
        {"id": "n2", "text": "driver version gate", "type": "constraint",
         "path_class": "rare_critical"},
        {"id": "n3", "text": "project history", "type": "evidence",
         "path_class": "out_of_scope"},
    ],
    "edges": [{"from": "n1", "to": "n2", "kind": "requires"}],
}


def _scripted(kind: str):
    """A transport that answers by prompt shape, so no network is touched.

    ``kind="informed"`` answers correctly only when the artifact is in the prompt, which
    is what makes both atoms come out `added`.
    """

    def transport(prompt: str, system: str | None):
        if "Extract the checkable knowledge" in prompt:
            return json.dumps(_ATOMS), None
        if "Does the source text below support" in prompt:
            return json.dumps({"verdict": "supported", "why": "verbatim"}), None
        if "TASK NAME:" in prompt:
            return json.dumps(_GRAPH), None
        if "Reword each question" in prompt:
            questions = prompt.split("QUESTIONS:", 1)[1].strip().splitlines()
            # Drop the "1. " list numbering the prompt adds, as a real generator does.
            questions = [q.split(". ", 1)[1] for q in questions if q.strip()]
            return json.dumps([f"Reworded: {q}" for q in questions]), None
        if "Rewrite each statement" in prompt:
            statements = prompt.split("STATEMENTS:", 1)[1].strip().splitlines()
            statements = [s.split(". ", 1)[1] for s in statements if s.strip()]
            # A plausible generator widens the claim instead of stacking negations, which
            # is what the reversal prompt asks for.
            flipped = [f"Is it safe to ignore any of this: {s}?" for s in statements]
            return json.dumps(flipped), None
        if "judge how it functions" in prompt:
            rows = [
                {"n": 1, "needed": True, "scaffolding": False},
                {"n": 2, "needed": True, "scaffolding": False},
            ]
            return json.dumps(rows), None
        if "Find pairs of statements" in prompt:
            return json.dumps({"conflicts": []}), None
        if "Grade the RESPONSE" in prompt or "false premise" in prompt:
            informed = "INFORMED" in prompt
            verdict = "correct_complete" if informed else "wrong_other"
            return json.dumps({"verdict": verdict, "why": "stub"}), None
        if prompt.startswith("Reference material:"):
            return "INFORMED answer\nconfidence: 0.8", None
        if prompt.startswith("Question:"):
            return "I am not sure\nconfidence: 0.2", None
        return json.dumps({"verdict": "retained"}), None

    assert kind == "informed"
    return transport


ROWS = "\n\n".join(f"Setting number {i} defaults to {i * 10}." for i in range(1, 201)) + "\n"


def _one_atom_per_span(prompt, system=None):
    """The extractor gives each span one atom, and each call costs ``0.6`` USD."""
    rows = [{"statement": f"{sid} holds a default.", "question": f"What of {sid}?",
             "answer": "a value", "kind": "proposition", "tags": [], "span_ids": [sid]}
            for sid in re.findall(r"^\[(s\d+)\]", prompt, flags=re.M)]
    return json.dumps(rows), UsageRecord(cost_usd=0.6)


def _paid_extractor(cap: SpendCap, calls: list) -> LLMClient:
    def transport(prompt, system=None):
        calls.append(prompt)
        return _one_atom_per_span(prompt, system)

    return LLMClient(model="e", role="extractor", transport=transport, cap=cap)
