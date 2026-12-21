# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The independent OpenClaw package's README describes these review and approval outcomes."""

import json
import runpy
from pathlib import Path
from unittest.mock import Mock

import pytest

pytest.importorskip("fcntl")
PLUGIN = Path(__file__).resolve().parents[1] / "integrations/openclaw-memory-review"
DAY = "2026-12-20"
EVENT = "From now on use TSV, as agreed with Finance."
OLD = "- Default report format: PDF"
NEW = "- Default report format: TSV"
MEMORY = OLD + "\n- Board reports always use signed PDF.\n"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(PLUGIN))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    command = runpy.run_path(str(PLUGIN / "review.py"))["command"]
    root = tmp_path / "workspace"
    notes = root / "memory"
    notes.mkdir(parents=True)
    (root / "MEMORY.md").write_text(MEMORY)
    (notes / "2026-12-01.md").write_text("An unrelated note")
    (notes / "2026-12-04.md").write_text("Finance authorizes the owner to change the default.")
    command(root, "checkpoint")
    (notes / f"{DAY}.md").write_text(EVENT)
    transport = Mock()
    monkeypatch.setitem(command.__globals__, "call", transport)
    return root, command, transport


def respond(transport, reply):
    transport.return_value = {"text": json.dumps(reply), "usage": {"inputTokens": 100}}


def test_implicit_policy_review_approval_and_undo(workspace):
    root, command, transport = workspace
    respond(transport, {"needs_context": "Finance policy"})
    assert command(root, "prepare", DAY, "sonnet")["status"] == "needs-context"
    messages = transport.call_args.args[0]
    assert set(json.loads(messages[1]["content"])["notes"]) == {"MEMORY.md", f"memory/{DAY}.md"}
    assert transport.call_args.kwargs["response_schema"]["additionalProperties"] is False
    respond(transport, {"old": OLD, "new": NEW, "evidence": EVENT})
    draft = command(root, "prepare", DAY, "sonnet", context_dates=["2026-12-04"])
    assert "memory/2026-12-04.md" in transport.call_args.args[0][1]["content"]
    assert (
        draft["files"] == 3
        and draft["usage"] == {"inputTokens": 100}
        and draft["evidence"] == EVENT
    )
    assert (root / "MEMORY.md").read_text() == MEMORY
    ticket = draft["id"]
    with pytest.raises(ValueError, match="matching approval"):
        command(root, "undo", ticket=ticket)
    command(root, "approve", ticket=ticket)
    assert (root / "MEMORY.md").read_text() == MEMORY.replace(OLD, NEW)
    with pytest.raises(ValueError, match="stale"):
        command(root, "approve", ticket=ticket)
    assert command(root, "prepare", DAY)["status"] == "unchanged" and transport.call_count == 2
    command(root, "undo", ticket=ticket)
    assert (root / "MEMORY.md").read_text() == MEMORY


@pytest.mark.parametrize(
    "answer",
    [[], {"old": OLD}, {"needs_context": ""}, {"old": OLD, "new": NEW, "evidence": "not quoted"}],
)
def test_reject_invalid_output(workspace, answer):
    root, command, transport = workspace
    respond(transport, answer)
    with pytest.raises(ValueError):
        command(root, "prepare", DAY, "sonnet")
    assert (root / "MEMORY.md").read_text() == MEMORY


def test_stale_sources_and_missing_context(workspace):
    root, command, transport = workspace
    assert command(root, "prepare", "2026-12-21")["status"] == "no-eligible-input"
    with pytest.raises(ValueError, match="missing context note"):
        command(root, "prepare", DAY, context_dates=["2026-12-02"])
    transport.assert_not_called()
    respond(transport, {"old": OLD, "new": NEW, "evidence": EVENT})
    draft = command(root, "prepare", DAY)
    (root / "memory/2026-12-04.md").write_text("Finance approval now required.")
    with pytest.raises(ValueError, match="stale"):
        command(root, "approve", ticket=draft["id"])
    assert (root / "MEMORY.md").read_text() == MEMORY
