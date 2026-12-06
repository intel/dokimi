# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unsupported arms checkpoints stay available for inspection but cannot seed a rerun."""

import json

import pytest

from dokimi.eval.arms_checkpoint import checkpoint_setup
from dokimi.files import InputError
from dokimi.treatments.arms import BaselineTreatment, DocTreatment


@pytest.mark.parametrize("session_turns, message", [(2, "judge context"), (None, "cannot be fingerprinted")])
def test_unsupported_runs_cannot_seed_a_resume(tmp_path, capsys, session_turns, message):
    config = {"session_turns": session_turns, "model": "gpt-4o", "provider": "openai"}
    arm = BaselineTreatment() if session_turns is not None else DocTreatment(None, reranker=object())
    questions = [{"id": "q1", "question": "How do I call this API?"}]
    assert checkpoint_setup(config, [arm], questions, None) == (None, None)
    assert capsys.readouterr() == ("", "")

    checkpoint = tmp_path / "arms.partial.json"
    checkpoint.write_text(json.dumps({
        "schema_version": "arms.v1",
        "arms": [arm.name],
        "answers": [],
        "partial": {"questions_requested": 1, "questions_recorded": 0, "resume_fingerprint": "sha256:" + "0" * 64},
    }), encoding="utf-8")
    with pytest.raises(InputError, match=rf"--resume-from .*{message}"):
        checkpoint_setup(config, [arm], questions, checkpoint)
