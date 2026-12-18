# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Synthetic memory stores exercise the checked Dream lifecycle through the CLI."""

import json
import os
from pathlib import Path

import pytest

from dokimi import artifacts
from dokimi.llm import LLM, Reply
from dokimi.llm_turn import ToolCall
from dokimi.memory import inventory
from dokimi.metrics.usage import UsageRecord
from tests.cli_inprocess import run_main

MODEL = "anthropic/claude-opus-4-6"
FIXTURE_PLAN = (Path(__file__).parent / "fixtures/artifacts/memory_dream.v1.json").read_text(encoding="utf-8")
USAGE = UsageRecord(n_calls=1, prompt_tokens=120, completion_tokens=20, cost_usd=0.02)
TOPIC = b"---\nname: Router\ndescription: Router details\ntype: project\n---\nUse teal for fallback.\r\n"
INDEX = b"# Memory\n- [Router](router.md)\n"
ARCHIVED_INDEX = "# Memory\n- [Router](archive/router.md)\n"
OPERATIONS = [
    {"op": "archive", "path": "router.md", "reason": "Retire the active entry."},
    {"op": "write", "path": "MEMORY.md", "reason": "Update links.", "text": ARCHIVED_INDEX},
]
CASES = [{"case": "channel", "prompt": "Which channel should I use? Output it in uppercase.",
          "expected_fact": "teal", "expected_output": "TEAL"}]


def _cli(command, *args, code=0, use_json=True):
    argv = ["memory", command, *map(str, args)]
    result = run_main([*argv, "--json"] if use_json else argv)
    assert result.returncode == code, (result.stdout, result.stderr)
    if not use_json:
        return result
    doc = json.loads(result.stdout)
    assert doc["kind"] == f"memory {command}"
    assert not artifacts.schema_errors("cli_output.v1", doc)
    return doc


def _json(path, document):
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


@pytest.fixture
def sample(tmp_path):
    current = tmp_path / "memory"
    current.mkdir()
    (current / "MEMORY.md").write_bytes(INDEX)
    (current / "router.md").write_bytes(TOPIC)
    (current / "defaults.md").write_bytes(TOPIC.replace(b"Router", b"Defaults"))
    (current / "meta.txt").write_bytes(b"preserve this\n")
    base = tmp_path / "old"
    base.mkdir()
    (base / "MEMORY.md").write_bytes(b"# Memory\n")
    (base / "router.md").write_bytes(TOPIC)
    (base / "defaults.md").write_bytes((current / "defaults.md").read_bytes())
    event = _json(tmp_path / "event.json", {"note": "Retire router, but keep its details.", "scope": ["defaults.md"]})
    return current, base, event


def _reply(monkeypatch, operations):
    inputs = []

    def chat(self, messages, **opts):
        inputs.append(json.loads(messages[-1]["content"]))
        return Reply(json.dumps({"operations": operations}), USAGE, model_id="pinned-dream")

    monkeypatch.setattr(LLM, "chat", chat)
    return inputs


def _dream(current, out, *opts, **kwargs):
    return _cli("dream", current, "--out", out, "--model", MODEL, *opts, **kwargs)


def _refuse_publish(monkeypatch):
    """The save fails after the paid call: the output path passed the pre-flight check, the publish is refused."""
    def refused(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(inventory.os, "link", refused)


def test_dream_reports_paid_usage_when_plan_cannot_be_saved(sample, tmp_path, monkeypatch):
    current, _, _ = sample
    calls = _reply(monkeypatch, [])
    out = tmp_path / "plan.json"
    _refuse_publish(monkeypatch)

    failed = _dream(current, out, "--max-usd", "1", code=2)

    assert len(calls) == 1
    assert failed["cost"]["calls"] == 1
    assert failed["cost"]["spent_usd"] == 0.02
    assert failed["cost"]["cap_usd"] == 1
    assert failed["error"]["code"] == "input"
    assert str(out) in failed["error"]["message"]
    assert failed["next"][0]["argv"][-2:] == ["dream", "--help"]
    assert not out.exists()


@pytest.mark.parametrize("leaf", ["dream", "recall"])
def test_an_output_that_cannot_be_saved_is_refused_before_any_model_call(sample, tmp_path, monkeypatch, leaf):
    current, _, _ = sample
    calls = _reply(monkeypatch, [])
    blocked = tmp_path / "file"
    blocked.write_bytes(b"existing contents")
    out = blocked / "out.json"
    plan = _json(tmp_path / "plan.json", json.loads(FIXTURE_PLAN))
    scoped = _json(tmp_path / "scoped.json", {**json.loads(FIXTURE_PLAN), "brief": {**json.loads(FIXTURE_PLAN)["brief"], "mode": "scoped"}})
    argv = ([current, "--out", out, "--model", MODEL] if leaf == "dream" else
            [plan, scoped, _json(tmp_path / "cases.json", CASES), "--model", MODEL, "--out", out])

    failed = _cli(leaf, *argv, code=2)

    assert calls == []
    assert str(out) in failed["error"]["message"]
    assert blocked.read_bytes() == b"existing contents"


def test_import_formats_and_private_output(sample, tmp_path):
    current, _, _ = sample
    dest = tmp_path / "snapshot.json"
    first = _cli("ingest", "claude-code", current, "--out", dest)
    again = tmp_path / "again.json"
    second = _cli("ingest", "claude-code", current, "--out", again)
    assert first["data"]["sha256"] == second["data"]["sha256"]
    assert dest.read_bytes() == again.read_bytes()
    if os.name != "nt":
        assert dest.stat().st_mode & 0o777 == 0o600
    _cli("ingest", "claude-code", current, "--out", dest, code=2)
    _cli("ingest", "claude-code", current, "--out", current / "no.json", code=2)

    work = tmp_path / "workspace"
    daily = work / "memory"
    daily.mkdir(parents=True)
    (work / "MEMORY.md").write_bytes(INDEX)
    (work / "agents.md").write_bytes(b"not imported\n")
    (daily / "2026-12-13.md").write_bytes(TOPIC)
    (daily / "not-a-date.md").write_bytes(b"not imported\n")
    claw = tmp_path / "claw.json"
    _cli("ingest", "openclaw", work, "--out", claw, use_json=False)
    assert sorted(artifacts.load_artifact("memory_snapshot", claw)["snapshot"]["notes"]) == [
        "MEMORY.md", "memory/2026-12-13.md"
    ]
    blocks = _json(tmp_path / "blocks.json", [{"id": "abc-123", "label": "channel", "value": "teal"}])
    letta = tmp_path / "letta.json"
    _cli("ingest", "letta", blocks, "--out", letta)
    assert artifacts.load_artifact("memory_snapshot", letta)["snapshot"]["notes"] == {"blocks/abc-123.md": "# channel\n\nteal"}
    _dream(current, tmp_path / "never.json", "--previous", letta, code=2)


@pytest.mark.parametrize("blocks", [{}, [1], [{"id": "../escape", "label": "x", "value": "x"}],
                                    [{"id": "dup", "label": "x", "value": "v"}] * 2])
def test_bad_letta_exports(blocks, tmp_path):
    source = _json(tmp_path / "blocks.json", blocks)
    _cli("ingest", "letta", source, "--out", tmp_path / "not-written.json", code=2)


def test_checked_dream_apply_rollback_and_drift(sample, tmp_path, monkeypatch):
    current, base, event = sample
    (base / "router.md").write_bytes(b"Old router.\n")
    origin = tmp_path / "session-origin"
    log = _json(tmp_path / "log.jsonl", {"type": "attachment", "uuid": "synthetic", "attachment": {
        "type": "nested_memory", "path": str(origin / "router.md"), "content": "DO NOT SEND LOG TEXT",
    }})
    protect = _json(tmp_path / "protect.json", ["defaults.md"])
    before = {file.name: file.read_bytes() for file in current.iterdir()}
    inputs = _reply(monkeypatch, OPERATIONS)
    baseline = tmp_path / "base.json"
    _cli("ingest", "claude-code", base, "--out", baseline)
    out = tmp_path / "plan.json"
    result = _dream(current, out, "--previous", baseline, "--event", event, "--protect", protect,
                    "--log", log, "--memory-root", origin, "--min-index-growth-bytes", 1)
    assert list(inputs[0]["notes"]) == ["MEMORY.md", "defaults.md", "router.md"]
    assert "DO NOT SEND" not in json.dumps(inputs)
    assert result["data"]["brief"]["mode"] == "scoped"
    assert result["data"]["protected_paths"] == ["defaults.md", "router.md"]
    assert result["data"]["report"]["protected"]["router.md"]["status"] == "relocated"
    assert "archive/router.md" in result["data"]["patch"]
    assert result["cost"]["calls"] == 1
    assert before == {file.name: file.read_bytes() for file in current.iterdir()}
    (current / "router.md").write_bytes(b"Concurrent change\n")
    assert not _cli("apply", current, out, code=1)["data"]["changed"]
    assert (current / "router.md").read_bytes() == b"Concurrent change\n"
    (current / "router.md").write_bytes(TOPIC)
    assert _cli("apply", current, out)["data"]["changed"]
    assert not _cli("apply", current, out)["data"]["changed"]
    assert (current / "archive" / "router.md").read_bytes() == TOPIC
    assert (current / "MEMORY.md").read_text(encoding="utf-8") == ARCHIVED_INDEX
    assert (current / "meta.txt").read_bytes() == before["meta.txt"]
    assert "Rolled back" in _cli("rollback", current, out, use_json=False).stdout
    assert not _cli("rollback", current, out)["data"]["changed"]
    assert before == {file.name: file.read_bytes() for file in current.iterdir() if file.is_file()}


def test_dream_skip_preview_and_bad_inputs(sample, tmp_path, monkeypatch):
    current, base, event = sample
    inputs = _reply(monkeypatch, [])
    path = tmp_path / "never.json"
    skipped = _dream(current, path, "--previous", base, "--min-index-growth-bytes", 500)
    assert skipped["verdict"] is None
    assert skipped["data"]["skipped"]
    _dream(current, path, "--min-index-growth-bytes", 1, code=2)
    _dream(current, path, "--repo", tmp_path / "missing", code=2)
    _cli("dream", current, "--model", MODEL, code=2)
    _dream(current, path, "--previous", base, "--event", event, "--dry-run")
    _dream(current, path, "--max-usd", "0.0001", code=3)
    bad = _json(tmp_path / "bad-event.json", {"scope": ["../escape.md"]})
    _dream(current, path, "--event", bad, code=2)
    assert not inputs and not path.exists()


@pytest.mark.parametrize(("operation", "reason"), [
    ({"op": "archive", "path": "router.md", "reason": "Outside scope."}, "outside the brief"),
    ({"op": "write", "path": "../escape.md", "reason": "No.", "text": "x"}, "snapshot-relative"),
    ({"op": "archive", "path": "MEMORY.md", "reason": "No."}, "cannot move"),
    ({"op": "remove", "path": "MEMORY.md", "reason": "No."}, "invalid Dream operation"),
    ({"op": "write", "path": "MEMORY.md", "text": "x"}, "needs string"),
])
def test_model_cannot_bypass_proposal_constraints(sample, tmp_path, monkeypatch, operation, reason):
    current, base, event = sample
    _reply(monkeypatch, [operation])
    path = tmp_path / "invalid.json"
    assert reason in _dream(current, path, "--previous", base, "--event", event, code=1)["reason"]
    assert not path.exists()


def test_validate_protected_and_new_lint_failures(sample, tmp_path, monkeypatch):
    current, _, _ = sample
    protect = _json(tmp_path / "protect.json", ["router.md"])
    _reply(monkeypatch, [
        {"op": "write", "path": "router.md", "reason": "Change protected content.", "text": "New content\n"},
        {"op": "write", "path": "MEMORY.md", "reason": "Add broken link.", "text": "- [Missing](missing.md)\n"},
    ])
    plan = tmp_path / "bad.json"
    report = _dream(current, plan, "--protect", protect, code=1)["data"]["report"]
    assert report["protected"]["router.md"]["status"] == "review"
    assert report["new_lint_failures"]
    assert _cli("apply", current, plan, code=1)["data"]["needs_review"]
    doc = json.loads(plan.read_text(encoding="utf-8"))
    doc["after"]["notes"]["router.md"] = "tampered"
    _cli("apply", current, _json(plan, doc), code=2)
    assert (current / "router.md").read_bytes() == TOPIC


@pytest.mark.parametrize("protected_path", ["MEMORY.md", "router.md"])
def test_dream_refuses_to_rewrite_a_protected_path_when_its_bytes_were_copied(
    sample, tmp_path, monkeypatch, protected_path,
):
    current, _, _ = sample
    original = (current / protected_path).read_bytes()
    protect = _json(tmp_path / "protect.json", [protected_path])
    _reply(monkeypatch, [
        {"op": "write", "path": protected_path, "reason": "Update the note.", "text": "# Changed\n"},
        {"op": "write", "path": "copied.md", "reason": "Keep the old bytes.", "text": original.decode()},
    ])
    plan = tmp_path / "copied.json"
    report = _dream(current, plan, "--protect", protect, code=1)["data"]["report"]
    assert report["protected"][protected_path]["status"] == "review"
    doc = json.loads(plan.read_text(encoding="utf-8"))
    doc["report"]["needs_review"] = False
    assert _cli("apply", current, _json(plan, doc), code=1)["data"]["needs_review"]
    assert (current / protected_path).read_bytes() == original
    assert not (current / "copied.md").exists()


def test_recall_binds_candidate_and_checks_only_its_regressions(sample, tmp_path, monkeypatch):
    current, _, event = sample
    full, scoped = tmp_path / "full.json", tmp_path / "scoped.json"
    _reply(monkeypatch, OPERATIONS)
    unknown = _json(tmp_path / "full-event.json", {**json.loads(event.read_text(encoding="utf-8")), "scope": None})
    _dream(current, full, "--event", unknown)
    _reply(monkeypatch, [])
    _dream(current, scoped, "--event", event)
    cases = _json(tmp_path / "cases.json", CASES)
    recording = tmp_path / "recall.json"
    _cli("recall", scoped, full, cases, "--model", MODEL, "--out", recording, code=2)

    def chat(self, messages, *, tools, max_tokens):
        assert tools[0]["function"]["name"] == "read_memory"
        archived = ARCHIVED_INDEX.strip() in messages[0]["content"]
        if len(messages) == 2:
            path = "../outside.md" if archived else "router.md"
            return Reply(None, USAGE, tool_calls=(ToolCall("id", "read_memory", json.dumps({"path": path})),))
        assert messages[-1]["content"] == ("No such memory note." if archived else TOPIC.decode())
        return Reply('{"fact":null,"output":"unknown"}' if archived else '{"fact":"teal","output":"TEAL"}', USAGE)

    monkeypatch.setattr(LLM, "chat", chat)
    measurement = _cli("recall", full, scoped, cases, "--model", MODEL, "--out", recording)
    assert measurement["verdict"] is None
    report = measurement["data"]["report"]
    assert report["trials"][0]["recall_lost"] == ["after_full"]
    assert report["trials"][0]["task_regressions"] == ["after_full"]
    assert _cli("probe", recording)["data"] == report
    _cli("apply", current, full, "--probe-recording", recording, code=1)
    _cli("apply", current, scoped, "--probe-recording", recording)
    forged = json.loads(recording.read_text(encoding="utf-8"))
    forged["snapshot_sha256"]["after_brief"] = "0" * 64
    _cli("apply", current, scoped, "--probe-recording", _json(recording, forged), code=2)


def test_interrupted_install_restores_original(sample, tmp_path, monkeypatch):
    current, _, _ = sample
    _reply(monkeypatch, OPERATIONS)
    out = tmp_path / "plan.json"
    _dream(current, out)
    rename = Path.rename

    def interrupt(path, target):
        if path.name == "staged":
            raise PermissionError("synthetic rename failure")
        return rename(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", interrupt)
        _cli("apply", current, out, code=2)
    assert not (tmp_path / ".memory.dokimi-dream").exists()
    assert (current / "router.md").read_bytes() == TOPIC
    (tmp_path / ".memory.dokimi-dream").mkdir()
    assert "interrupted transaction" in _cli("apply", current, out, code=1)["reason"]


def test_apply_reports_an_installed_update_with_incomplete_cleanup(sample, tmp_path, monkeypatch):
    from dokimi.memory import publish

    current, _, _ = sample
    _reply(monkeypatch, OPERATIONS)
    plan = tmp_path / "plan.json"
    _dream(current, plan)
    transaction = tmp_path / ".memory.dokimi-dream"
    rmtree = publish.shutil.rmtree

    def leave_transaction(path, *, onerror=None, **options):
        if path == transaction:
            error = PermissionError("synthetic cleanup denial")
            onerror(os.rmdir, str(path), (PermissionError, error, None))
        else:
            rmtree(path, onerror=onerror, **options)

    with monkeypatch.context() as patch:
        patch.setattr(publish.shutil, "rmtree", leave_transaction)
        result = _cli("apply", current, plan, code=2)
    assert "update installed" in result["error"]["message"]
    assert str(transaction) in result["error"]["message"]
    assert (transaction / "original" / "router.md").read_bytes() == TOPIC
    assert (current / "archive" / "router.md").read_bytes() == TOPIC


def test_apply_does_not_mistake_the_next_transaction_for_failed_cleanup(sample, tmp_path, monkeypatch):
    from dokimi.memory import publish

    current, _, _ = sample
    _reply(monkeypatch, OPERATIONS)
    plan = tmp_path / "plan.json"
    _dream(current, plan)
    transaction = tmp_path / ".memory.dokimi-dream"
    rmtree = publish.shutil.rmtree

    def start_next_transaction(path, **options):
        rmtree(path, **options)
        if path == transaction:
            transaction.mkdir()
            (transaction / "next-update").touch()

    with monkeypatch.context() as patch:
        patch.setattr(publish.shutil, "rmtree", start_next_transaction)
        assert _cli("apply", current, plan)["data"]["changed"]
    assert (transaction / "next-update").exists()


@pytest.mark.parametrize("note", ["router.md", "topic.MD", ".md"])
def test_dream_rejects_new_stale_references(sample, tmp_path, monkeypatch, note):
    from dokimi import process

    current, _, _ = sample
    repo = tmp_path / "repository"
    repo.mkdir()
    for args in (("init",), ("-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.test",
                              "commit", "--allow-empty", "-m", "Initial commit")):
        assert process.git("-C", str(repo), *args).returncode == 0
    _reply(monkeypatch, [
        {"op": "write", "path": note, "reason": "Amend the note.", "text": TOPIC.decode() + "\nrepo:missing.txt\n"},
    ])
    plan = tmp_path / "stale.json"
    assert _dream(current, plan, "--repo", repo, code=1)["data"]["report"]["new_stale_references"] == [
        {"file": note, "kind": "file", "target": "missing.txt", "expected": None}
    ]
    _cli("apply", current, plan, code=1)
    unchecked = tmp_path / "unchecked.json"
    _dream(current, unchecked)
    _cli("apply", current, unchecked, "--repo", repo, code=1)


def test_apply_preserves_the_dot_md_note(sample, tmp_path, monkeypatch):
    current, _, _ = sample
    _reply(monkeypatch, [
        {"op": "write", "path": ".md", "reason": "Add a note.", "text": TOPIC.decode()},
    ])
    plan = tmp_path / "plan.json"
    _dream(current, plan)
    _cli("apply", current, plan)
    assert (current / ".md").read_bytes() == TOPIC


def test_invalid_recall_cases_are_refused_before_model(sample, tmp_path, monkeypatch):
    current, _, event = sample
    inputs = _reply(monkeypatch, [])
    full, scoped = tmp_path / "full.json", tmp_path / "scoped.json"
    unknown = _json(tmp_path / "full-event.json", {**json.loads(event.read_text(encoding="utf-8")), "scope": None})
    _dream(current, full, "--event", unknown)
    _dream(current, scoped, "--event", event)
    cases = tmp_path / "cases.json"
    for bad in ({}, [1], [{**CASES[0], "prompt": 0}], [{**CASES[0], "case": "../wrong"}], CASES * 2):
        _cli("recall", full, scoped, _json(cases, bad), "--model", MODEL, "--out", tmp_path / "no.json", code=2)
    assert len(inputs) == 2


def test_verifies_openclaw_selected_paths_and_live_symlinks(sample, tmp_path, monkeypatch):
    current, _, _ = sample
    _reply(monkeypatch, [])
    plan = tmp_path / "plan.json"
    _dream(current, plan)
    alias = current / "another.md"
    try:
        alias.symlink_to(tmp_path / "outside.md")
    except OSError:
        pytest.skip("cannot create a symbolic link")
    _cli("ingest", "openclaw", current, "--out", tmp_path / "okay.json")
    _cli("apply", current, plan, code=2)
    (current / "MEMORY.md").unlink()
    (current / "MEMORY.md").symlink_to(alias)
    _cli("ingest", "openclaw", current, "--out", tmp_path / "refused.json", code=2)


def test_recall_runs_under_budget_and_stops_before_first_call(sample, tmp_path, monkeypatch):
    current, _, event = sample
    inputs = _reply(monkeypatch, [])
    full, scoped = tmp_path / "full.json", tmp_path / "scoped.json"
    unknown = _json(tmp_path / "full-event.json", {**json.loads(event.read_text(encoding="utf-8")), "scope": None})
    _dream(current, full, "--event", unknown)
    _dream(current, scoped, "--event", event)
    cases = _json(tmp_path / "cases.json", CASES)
    out = tmp_path / "never.json"
    stopped = _cli("recall", full, scoped, cases, "--model", MODEL, "--out", out, "--max-usd", "0.00001", code=3)
    assert stopped["status"] == "budget_stopped"
    assert stopped["cost"]["calls"] == 0
    assert len(inputs) == 2
    assert not out.exists()

    monkeypatch.setattr(LLM, "chat", lambda *a, **kw: Reply('{"fact":"teal","output":"TEAL"}', USAGE))
    done = _cli("recall", full, scoped, cases, "--model", MODEL, "--out", out, "--max-usd", 1)
    assert done["cost"]["calls"] == 3
    assert done["cost"]["spent_usd"] == 0.06
    assert all(arm["recalled"] == 1 for arm in done["data"]["report"]["arms"].values())


def test_recall_reports_paid_usage_when_recording_cannot_be_saved(sample, tmp_path, monkeypatch):
    current, _, event = sample
    _reply(monkeypatch, [])
    full, scoped = tmp_path / "full.json", tmp_path / "scoped.json"
    unknown = _json(tmp_path / "full-event.json", {**json.loads(event.read_text(encoding="utf-8")), "scope": None})
    _dream(current, full, "--event", unknown)
    _dream(current, scoped, "--event", event)
    cases = _json(tmp_path / "cases.json", CASES)
    out = tmp_path / "recall.json"
    monkeypatch.setattr(LLM, "chat", lambda *a, **kw: Reply('{"fact":"teal","output":"TEAL"}', USAGE))
    _refuse_publish(monkeypatch)

    failed = _cli("recall", full, scoped, cases, "--model", MODEL, "--out", out, "--max-usd", "1", code=2)

    assert failed["cost"]["calls"] == 3
    assert failed["cost"]["spent_usd"] == 0.06
    assert failed["cost"]["cap_usd"] == 1
    assert failed["error"]["code"] == "input"
    assert str(out) in failed["error"]["message"]
    assert failed["next"][0]["argv"][-2:] == ["recall", "--help"]
    assert not out.exists()


def test_concurrent_ingest_preserves_first_artifact(sample, tmp_path, monkeypatch):
    current, _, _ = sample
    link = os.link
    out = tmp_path / "result.json"

    def concurrent_writer(staged, target):
        target.write_bytes(b"incumbent\n")
        link(staged, target)

    monkeypatch.setattr(os, "link", concurrent_writer)
    _cli("ingest", "claude-code", current, "--out", out, code=2)
    assert out.read_bytes() == b"incumbent\n"
    assert list(tmp_path.glob(".dokimi-memory-*")) == []


def test_new_lint_failure_is_counted_even_if_its_message_already_exists(sample, tmp_path, monkeypatch):
    current, _, _ = sample
    bad_link = "- [Missing](absent.md)\n"
    (current / "MEMORY.md").write_text(bad_link, encoding="utf-8")
    _reply(monkeypatch, [{"op": "write", "path": "MEMORY.md", "reason": "Add link.", "text": bad_link * 2}])
    report = _dream(current, tmp_path / "review.json", code=1)["data"]["report"]
    assert [f["rule"] for f in report["new_lint_failures"]] == ["index-dead-link"]


def test_recall_rejects_different_event_or_baseline(sample, tmp_path, monkeypatch):
    current, base, event = sample
    inputs = _reply(monkeypatch, [])
    full, scoped = tmp_path / "full.json", tmp_path / "scoped.json"
    _dream(current, full)
    _dream(current, scoped, "--event", event)
    cases = _json(tmp_path / "cases.json", CASES)
    out = tmp_path / "recall.json"
    assert "match on snapshots, evidence" in _cli("recall", full, scoped, cases, "--model", MODEL,
                                                   "--out", out, code=2)["error"]["message"]
    full_with_previous = tmp_path / "full-with-previous.json"
    unknown = _json(tmp_path / "full-event.json", {**json.loads(event.read_text(encoding="utf-8")), "scope": None})
    _dream(current, full_with_previous, "--event", unknown, "--previous", base)
    _cli("recall", full_with_previous, scoped, cases, "--model", MODEL, "--out", out, code=2)
    assert len(inputs) == 3
    assert not out.exists()


def test_dream_text_patch_shows_empty_note_creation(sample, tmp_path, monkeypatch):
    current, _, _ = sample
    _reply(monkeypatch, [{"op": "write", "path": "empty.md", "reason": "Reserve a note.", "text": ""}])
    plan = tmp_path / "plan.json"
    output = _dream(current, plan, use_json=False).stdout
    assert "--- /dev/null\n+++ after/empty.md\n" in output


_POSIX_USER = pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permissions as a non-root user")


@_POSIX_USER
def test_archive_and_rollback_preserve_moved_note_permissions(sample, tmp_path, monkeypatch):
    current, _, _ = sample
    (current / "router.md").chmod(0o664)
    _reply(monkeypatch, OPERATIONS)
    plan = tmp_path / "plan.json"
    _dream(current, plan)
    _cli("apply", current, plan)
    assert (current / "archive" / "router.md").stat().st_mode & 0o777 == 0o664
    _cli("rollback", current, plan)
    assert (current / "router.md").stat().st_mode & 0o777 == 0o664


@_POSIX_USER
@pytest.mark.parametrize("locked", [".", "archive"])
def test_failed_apply_does_not_block_the_next_apply(sample, tmp_path, monkeypatch, locked):
    current, _, _ = sample
    (current / "archive").mkdir()
    (current / "archive" / "old.md").write_bytes(TOPIC)
    _reply(monkeypatch, OPERATIONS)
    plan = tmp_path / "plan.json"
    _dream(current, plan)
    (current / locked).chmod(0o555)
    try:
        _cli("apply", current, plan, code=2)
    finally:
        (current / locked).chmod(0o755)
    assert not (tmp_path / ".memory.dokimi-dream").exists()
    assert (current / "router.md").read_bytes() == TOPIC
    _cli("apply", current, plan)
    assert (current / "archive" / "router.md").read_bytes() == TOPIC


def test_unreadable_session_log_is_refused_before_the_model(sample, tmp_path, monkeypatch):
    current, _, _ = sample
    inputs = _reply(monkeypatch, [])
    log = _json(tmp_path / "s1.jsonl", {"type": "system", "subtype": "compact_boundary", "uuid": "meta"})
    (tmp_path / "s1" / "subagents" / "agent-a.jsonl").mkdir(parents=True)
    out = tmp_path / "plan.json"
    assert "unreadable" in _dream(current, out, "--log", log, code=2)["error"]["message"]
    assert not inputs and not out.exists()


@pytest.mark.parametrize("files", [{}, {"README.md": "# Tool\n", "Makefile": "all:\n"}])
def test_dream_refuses_a_directory_that_is_not_a_memory_store_before_the_model(tmp_path, monkeypatch, files):
    store = tmp_path / "store"
    store.mkdir()
    for name, text in files.items():
        (store / name).write_text(text, encoding="utf-8")
    inputs = _reply(monkeypatch, [])
    out = tmp_path / "plan.json"
    _dream(store, out, code=2)
    _dream(store, out, "--dry-run", code=2)
    assert not inputs and not out.exists()


@_POSIX_USER
def test_unsearchable_openclaw_workspace_is_refused(tmp_path):
    work = tmp_path / "workspace"
    (work / "memory").mkdir(parents=True)
    (work / "MEMORY.md").write_bytes(INDEX)
    (work / "memory" / "2026-12-01.md").write_bytes(TOPIC)
    out = tmp_path / "claw.json"
    work.chmod(0)
    try:
        _cli("ingest", "openclaw", work, "--out", out, code=2)
    finally:
        work.chmod(0o755)
    assert not out.exists()



def test_apply_rejects_a_bound_recording_without_a_successful_baseline(sample, tmp_path, monkeypatch):
    current, _, event = sample
    full, scoped, recording = (tmp_path / name for name in ("full.json", "scoped.json", "recall.json"))
    _reply(monkeypatch, OPERATIONS)
    unknown = _json(tmp_path / "unknown.json", {**json.loads(event.read_bytes()), "scope": None})
    _dream(current, full, "--event", unknown)
    _reply(monkeypatch, [])
    _dream(current, scoped, "--event", event)
    monkeypatch.setattr(LLM, "chat", lambda *a, **k: Reply(None, USAGE, finish_reason="length"))
    cases = _json(tmp_path / "cases.json", CASES)
    _cli("recall", full, scoped, cases, "--model", MODEL, "--out", recording)

    result = _cli("apply", current, full, "--probe-recording", recording, code=3)
    assert result["verdict"] == "inconclusive" and "original" in result["reason"]
    assert (current / "router.md").read_bytes() == TOPIC


def test_dream_prices_and_uses_the_requested_reply_budget(sample, tmp_path, monkeypatch):
    current, _, _ = sample
    (current / "MEMORY.md").write_text("# Memory\n" + "long note " * 1500, encoding="utf-8")
    path = tmp_path / "plan.json"
    opts = ("--max-output-tokens", "8192")
    preview = _dream(current, path, "--dry-run", *opts)
    assert preview["data"]["estimate"]["reply_tokens"] == 8192
    calls = []

    def chat(self, messages, *, max_tokens):
        calls.append(max_tokens)
        return Reply('{"operations": []}', USAGE, model_id="pinned-dream")

    monkeypatch.setattr(LLM, "chat", chat)
    _dream(current, path, *opts)
    assert calls == [8192]
    assert json.loads(path.read_bytes())["max_output_tokens"] == 8192


def test_recall_matches_legacy_proposal_budget(sample, tmp_path, monkeypatch):
    from dokimi.memory.recall import matched_plans

    current, _, event = sample
    _reply(monkeypatch, [])
    full, scoped = tmp_path / "full.json", tmp_path / "scoped.json"
    unknown = _json(tmp_path / "unknown.json", {**json.loads(event.read_bytes()), "scope": None})
    _dream(current, full, "--event", unknown)
    legacy = json.loads(full.read_bytes())
    del legacy["max_output_tokens"]
    _json(full, legacy)
    _dream(current, scoped, "--event", event)
    assert len(matched_plans(str(full), str(scoped))) == 3
    larger = tmp_path / "larger.json"
    _dream(current, larger, "--event", event, "--max-output-tokens", "8192")
    out = tmp_path / "recall.json"
    result = _cli("recall", full, larger, _json(tmp_path / "cases.json", CASES),
                  "--model", MODEL, "--out", out, code=2)
    assert "output token limit" in result["error"]["message"]
    assert not out.exists()


def test_an_output_under_missing_folders_is_checked_at_the_nearest_folder_that_exists(tmp_path, monkeypatch):
    probed = []
    monkeypatch.setattr(inventory, "can_write", lambda path, **kw: probed.append((Path(path), kw)) or True)
    inventory.check_output(tmp_path / "new" / "deeper" / "out.json")
    assert probed == [(tmp_path, {"make_dir": True})]  # save makes the folders and a staging folder


def test_an_output_whose_nearest_folder_takes_no_new_folder_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(inventory, "can_write", lambda path, **kw: False)
    with pytest.raises(inventory.InputError, match=r"takes no new directory"):
        inventory.check_output(tmp_path / "new" / "out.json")


def test_the_walk_to_an_existing_folder_stops_at_the_root(tmp_path, monkeypatch):
    # a drive that is not there: nothing on the path exists, and the walk must end at its root, not loop there
    probed = []
    monkeypatch.setattr(inventory.os.path, "lexists", lambda path: False)
    monkeypatch.setattr(Path, "is_dir", lambda self: True)
    monkeypatch.setattr(inventory, "can_write", lambda path, **kw: probed.append(Path(path)) or True)
    out = tmp_path / "out.json"
    inventory.check_output(out)
    assert probed == [Path(out.absolute().anchor)]


@pytest.mark.skipif(os.name == "nt", reason="a symbolic link needs a privilege on Windows")
@pytest.mark.parametrize("leaf", ["dream", "recall"])
def test_an_output_under_a_dangling_link_is_refused_before_any_model_call(sample, tmp_path, monkeypatch, leaf):
    # save makes the output's folders as given, and cannot make one where a link to nothing stands
    current, _, _ = sample
    calls = _reply(monkeypatch, [])
    (tmp_path / "link").symlink_to(tmp_path / "missing")
    out = tmp_path / "link" / "out.json"
    plan = _json(tmp_path / "plan.json", json.loads(FIXTURE_PLAN))
    scoped = _json(tmp_path / "scoped.json", {**json.loads(FIXTURE_PLAN), "brief": {**json.loads(FIXTURE_PLAN)["brief"], "mode": "scoped"}})
    argv = ([current, "--out", out, "--model", MODEL] if leaf == "dream" else
            [plan, scoped, _json(tmp_path / "cases.json", CASES), "--model", MODEL, "--out", out])

    failed = _cli(leaf, *argv, code=2)

    assert calls == []
    assert str(out) in failed["error"]["message"]
    assert not (tmp_path / "missing").exists()
