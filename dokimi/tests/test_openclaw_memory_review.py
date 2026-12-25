# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The independent OpenClaw package's README describes these review and approval outcomes."""

import json
import runpy
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError, NoCredentialsError, ReadTimeoutError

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


@pytest.mark.parametrize("separator", ["\x0c", "\x85", "\u2028"])
@pytest.mark.parametrize("prefix", ["", OLD + "\n"])
def test_reject_nonmatching_line_boundary(workspace, separator, prefix):
    root, command, transport = workspace
    original = prefix + OLD + separator + "\n"
    (root / "MEMORY.md").write_text(original)
    respond(transport, {"old": OLD, "new": NEW, "evidence": EVENT})
    with pytest.raises(ValueError, match="anchor"):
        command(root, "prepare", DAY)
    assert (root / "MEMORY.md").read_text() == original


def test_approve_refuses_a_previously_saved_noop_proposal(workspace, tmp_path):
    root, command, transport = workspace
    respond(transport, {"old": OLD, "new": NEW, "evidence": EVENT})
    ticket = command(root, "prepare", DAY)["id"]
    state, = (tmp_path / "state").glob("dokimi-memory-review/*")
    record = json.loads((state / f"{ticket}.json").read_bytes())
    record.update(after=record["before"], diff="")
    data = json.dumps(record).encode()
    noop_ticket = command.__globals__["digest"](data)
    (state / f"{noop_ticket}.json").write_bytes(data)
    with pytest.raises(ValueError, match="does not change MEMORY.md"):
        command(root, "approve", ticket=noop_ticket)
    assert (root / "MEMORY.md").read_text() == MEMORY
    assert not list(state.glob("approved-*.json"))


@pytest.mark.parametrize("quote", ["TSV", "Use", "Keep signed PDF."])
def test_evidence_must_link_an_explicit_format_to_the_request(workspace, quote):
    root, command, transport = workspace
    (root / "memory" / f"{DAY}.md").write_text("Use TSV. Keep signed PDF.")
    respond(transport, {"old": OLD, "new": NEW, "evidence": quote})
    with pytest.raises(ValueError, match="evidence"):
        command(root, "prepare", DAY)


@pytest.mark.parametrize(
    "event, context", [("Use TSV.", []), ("Follow the usual Finance arrangement.", ["2026-12-04"])]
)
def test_evidence_allows_brief_requests_and_contextual_references(workspace, event, context):
    root, command, transport = workspace
    (root / "memory" / f"{DAY}.md").write_text(event)
    (root / "memory/2026-12-04.md").write_text("The Finance arrangement permits TSV.")
    respond(transport, {"old": OLD, "new": NEW, "evidence": event})
    assert command(root, "prepare", DAY, context_dates=context)["status"] == "pending"


def test_evidence_preserves_a_policy_reference_despite_unrelated_format_mention(workspace):
    root, command, transport = workspace
    quote = "Follow the usual Finance arrangement."
    (root / "memory" / f"{DAY}.md").write_text(quote + "\nLast week's TSV export failed.")
    (root / "memory/2026-12-04.md").write_text("The Finance arrangement permits TSV.")
    respond(transport, {"old": OLD, "new": NEW, "evidence": quote})
    draft = command(root, "prepare", DAY, context_dates=["2026-12-04"])
    assert draft["status"] == "pending" and draft["evidence"] == quote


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


def test_prepare_reviews_selected_note_that_predates_checkpoint(workspace):
    root, command, transport = workspace
    command(root, "checkpoint")
    respond(transport, {})
    assert command(root, "prepare", DAY)["status"] == "no-proposal"
    messages = transport.call_args.args[0]
    assert set(json.loads(messages[1]["content"])["notes"]) == {"MEMORY.md", f"memory/{DAY}.md"}
    assert command(root, "prepare", DAY)["status"] == "unchanged"
    transport.assert_called_once()


@pytest.mark.parametrize("tag", ["", "json", "JSON"])
def test_prepare_accepts_json_in_a_code_fence(workspace, tag):
    root, command, transport = workspace
    transport.return_value = {"text": f"```{tag}\n{{}}\n```", "usage": {}}
    assert command(root, "prepare", DAY)["status"] == "no-proposal"


@pytest.mark.parametrize(
    "failure, message",
    [
        (NoCredentialsError(), "Unable to locate credentials"),
        (ClientError({"Error": {"Code": "AccessDeniedException"}}, "Converse"), "AccessDeniedException"),
        (ReadTimeoutError(endpoint_url="https://bedrock.example"), "Read timeout"),
    ],
)
def test_cli_reports_bedrock_failures_without_traceback(workspace, monkeypatch, capsys, failure, message):
    import provider

    root, _, _ = workspace
    entry = str(PLUGIN / "review.py")
    monkeypatch.setattr(provider, "call", Mock(side_effect=failure))
    monkeypatch.setattr(sys, "argv", [entry, str(root), "prepare", "--date", DAY])
    with pytest.raises(SystemExit) as error:
        runpy.run_path(entry, run_name="__main__")
    assert error.value.code == 1
    stderr = capsys.readouterr().err
    assert stderr.startswith("memory-review: ")
    assert message in stderr
    assert "Traceback" not in stderr


def test_repeat_and_invalidate_settled_review(workspace):
    root, command, transport = workspace
    respond(transport, {})
    assert command(root, "prepare", DAY)["status"] == "no-proposal"
    assert command(root, "prepare", DAY)["status"] == "unchanged"
    assert transport.call_count == 1
    assert command(root, "prepare", DAY, "sonnet")["status"] == "no-proposal"
    assert (
        command(root, "prepare", DAY, "sonnet", context_dates=["2026-12-04"])["status"]
        == "no-proposal"
    )
    (root / "memory" / f"{DAY}.md").write_text("Correction. " + EVENT)
    respond(transport, {"old": OLD, "new": NEW, "evidence": EVENT})
    draft = command(root, "prepare", DAY, "sonnet", context_dates=["2026-12-04"])
    duplicate = command(root, "prepare", DAY, "sonnet", context_dates=["2026-12-04"])
    assert duplicate["cached"] and duplicate["id"] == draft["id"] and "usage" not in duplicate
    assert transport.call_count == 4


def test_superseded_even_after_value_restored_and_undo_reopens(workspace):
    root, command, transport = workspace
    early = "2026-12-01"
    early_note = "Use CSV routinely."
    (root / "memory" / f"{early}.md").write_text(early_note)
    respond(transport, {"old": OLD, "new": "- Default report format: CSV", "evidence": early_note})
    old = command(root, "prepare", early)
    respond(transport, {"old": OLD, "new": NEW, "evidence": EVENT})
    newer = command(root, "prepare", DAY)
    command(root, "approve", ticket=newer["id"])
    assert command(root, "prepare", early) == {"status": "superseded", "approved_date": DAY}
    with pytest.raises(ValueError, match="superseded"):
        command(root, "approve", ticket=old["id"])
    (root / "memory/2026-12-21.md").write_text("Unrelated.")
    command(root, "undo", ticket=newer["id"])
    assert (root / "MEMORY.md").read_text() == MEMORY
    respond(transport, {})
    assert command(root, "prepare", early)["status"] == "no-proposal"
    assert transport.call_count == 3


@pytest.mark.parametrize("target", ["marker", "memory"])
def test_interrupted_approval_recovered_on_next_command(workspace, monkeypatch, target):
    root, command, transport = workspace
    respond(transport, {"old": OLD, "new": NEW, "evidence": EVENT})
    ticket = command(root, "prepare", DAY)["id"]
    original = command.__globals__["atomic"]

    def fail(path, data):
        if (target == "marker" and path.name.startswith("approved-")) or (
            target == "memory" and path == root / "MEMORY.md"
        ):
            raise OSError("injected write failure")
        original(path, data)

    with monkeypatch.context() as m:
        m.setitem(command.__globals__, "atomic", fail)
        with pytest.raises(OSError, match="injected"):
            command(root, "approve", ticket=ticket)
    assert (root / "MEMORY.md").read_text() == MEMORY
    assert command(root, "approve", ticket=ticket)["status"] == "applied"
    assert command(root, "undo", ticket=ticket)["status"] == "undone"


def test_interrupted_transition_identifies_its_journal(workspace, tmp_path, monkeypatch):
    root, command, transport = workspace
    respond(transport, {"old": OLD, "new": NEW, "evidence": EVENT})
    ticket = command(root, "prepare", DAY)["id"]
    atomic = command.__globals__["atomic"]
    memory = root / "MEMORY.md"

    def fail_memory_write(path, data):
        if path == memory:
            raise OSError("injected write failure")
        atomic(path, data)

    with monkeypatch.context() as m:
        m.setitem(command.__globals__, "atomic", fail_memory_write)
        with pytest.raises(OSError, match="injected"):
            command(root, "approve", ticket=ticket)

    journal, = (tmp_path / "state").glob("dokimi-memory-review/*/transition.json")
    change = json.loads(journal.read_bytes())
    memory.write_text("Owner edit\n")
    with pytest.raises(ValueError, match="interrupted review") as error:
        command(root, "checkpoint")
    assert str(journal) in str(error.value)
    assert change["before"] in str(error.value)
    assert change["after"] in str(error.value)
    assert journal.exists()
    assert memory.read_text() == "Owner edit\n"

    memory.write_text(MEMORY)
    assert command(root, "checkpoint")["status"] == "checkpointed"
    assert not journal.exists()


def test_owner_rejection_survives_scheduler_retries(workspace):
    """README: an owner's rejection settles this date for these source revisions."""
    root, command, transport = workspace
    respond(transport, {"old": OLD, "new": NEW, "evidence": EVENT})
    first = command(root, "prepare", DAY)["id"]
    assert command(root, "reject", ticket=first) == {"status": "rejected"}
    assert command(root, "reject", ticket=first) == {"status": "rejected"}
    command(root, "checkpoint")
    assert command(root, "prepare", DAY, "sonnet") == {"status": "rejected"}
    assert transport.call_count == 1
    with pytest.raises(ValueError, match="rejected"):
        command(root, "approve", ticket=first)
    assert (root / "MEMORY.md").read_text() == MEMORY
    (root / "memory/2026-12-21.md").write_text("Unrelated meeting.")
    assert command(root, "prepare", DAY) == {"status": "rejected"}
    assert transport.call_count == 1
    assert command(root, "prepare", DAY, context_dates=["2026-12-04"])["status"] == "pending"
    (root / "memory" / f"{DAY}.md").write_text(EVENT + " Owner has reconsidered.")
    new = command(root, "prepare", DAY)
    assert new["status"] == "pending" and new["id"] != first and transport.call_count == 3
    with pytest.raises(ValueError, match="stale"):
        command(root, "reject", ticket=first)
    assert command(root, "approve", ticket=new["id"])["status"] == "applied"
    with pytest.raises(ValueError, match="stale"):
        command(root, "reject", ticket=new["id"])


def test_owner_rejection_ignores_notes_outside_the_review(workspace):
    """README: the rejection covers the sources the model reviewed, not every changed note."""
    root, command, transport = workspace
    (root / "memory/2026-12-21.md").write_text("Unrelated meeting.")
    (root / "memory/2026-12-04.md").write_text("Finance now authorizes TSV.")
    respond(transport, {"old": OLD, "new": NEW, "evidence": EVENT})
    first = command(root, "prepare", DAY)["id"]
    assert command(root, "reject", ticket=first) == {"status": "rejected"}
    (root / "memory/2026-12-21.md").write_text("Unrelated meeting, moved.")
    assert command(root, "prepare", DAY) == {"status": "rejected"}
    assert transport.call_count == 1
    assert command(root, "prepare", DAY, context_dates=["2026-12-04"])["status"] == "pending"
    assert transport.call_count == 2


def test_reject_pre_upgrade_ticket(workspace, tmp_path):
    """README: pre-0.1.2 tickets retain the full source inventory."""
    import hashlib

    root, command, transport = workspace
    respond(transport, {"old": OLD, "new": NEW, "evidence": EVENT})
    ticket = command(root, "prepare", DAY)["id"]
    saved = next((tmp_path / "state").rglob(ticket + ".json"))
    record = json.loads(saved.read_bytes())
    del record["source_paths"], record["context_dates"]
    legacy = json.dumps(record).encode()
    old_id = hashlib.sha256(legacy).hexdigest()
    saved.with_name(old_id + ".json").write_bytes(legacy)
    assert command(root, "reject", ticket=old_id) == {"status": "rejected"}
    assert command(root, "prepare", DAY, context_dates=["2026-12-04"]) == {"status": "rejected"}
    with pytest.raises(ValueError, match="rejected"):
        command(root, "approve", ticket=ticket)
    assert transport.call_count == 1


def test_plugin_api_declares_a_minimum_without_capping_host_upgrades():
    package = json.loads((PLUGIN / "package.json").read_text(encoding="utf-8"))
    assert package["openclaw"]["compat"]["pluginApi"] == ">=2026.12.18-beta.2"
