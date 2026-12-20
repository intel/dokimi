# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The session-to-event-to-brief workflow from docs/memory.md."""

import json
import os

import pytest

from dokimi.artifacts import validate_artifact
from tests.cli_inprocess import run_main


def _cli(leaf, *args, rc=0, json_output=True):
    argv = ["memory", leaf, *map(str, args)]
    result = run_main([*argv, "--json"] if json_output else argv)
    assert result.returncode == rc, (result.stdout, result.stderr)
    if not json_output:
        return result.stdout
    doc = json.loads(result.stdout)
    assert doc["schema_version"] == "cli_output.v1"
    assert doc["kind"] == f"memory {leaf}"
    assert doc["cost"]["calls"] == 0
    if rc:
        assert doc["error"]["code"] == "input"
        return doc
    assert doc["status"] == "complete"
    if leaf == "event":
        validate_artifact("memory_event", doc["data"])
    return doc["data"]


def _write(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))


@pytest.fixture
def snapshots(tmp_path):
    common = {
        "MEMORY.md": "# Memory\n[Unrelated](idle.md)\n",
        "defaults.md": "Default channel. See [[channel-rule]].\n",
        "channel_rule.md": "Fallback rules. See [[defaults]].\n",
        "idle.md": "Unrelated.\n",
        "archive/delivery.md": "Delivery note.\n",
        "explicit.md": "User reference.\n",
    }
    old, new = tmp_path / "before", tmp_path / "after"
    _write(old, {**common, "router.md": "Old routing.\n", "legacy.md": "Retained text.\n"})
    _write(new, {**common, "router.md": "See [default](defaults.md).\n",
                 "archive/legacy.md": "Retained text.\n", "new.md": "New topic.\n"})
    return old, new


def _record(kind, ident, content, **kwargs):
    return {"type": kind, "uuid": ident, "message": {"content": content}, **kwargs}


def _read(path, label="tool1"):
    return _record("assistant", f"read-{label}", [{"type": "tool_use", "name": "Read", "id": label,
                                                  "input": {"file_path": str(path)}}])


def _result(label="tool1", *, failed=False):
    return _record("user", f"result-{label}", [{"type": "tool_result", "tool_use_id": label,
                                               "is_error": failed, "content": "PRIVATE_RESULT"}])


def _log(path, *records):
    text = "\n".join(item if isinstance(item, str) else json.dumps(item) for item in records)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8")
    return path


def _brief(tmp_path, snapshots, event):
    event_file = tmp_path / "event.json"
    event_file.write_text(json.dumps(event), encoding="utf-8")
    return _cli("brief", *snapshots, "--event", event_file)


def test_event_projects_paths_and_is_consumed_by_brief(snapshots, tmp_path, monkeypatch):
    monkeypatch.setenv("DOKIMI_RUN_ID", "memory-event-test")
    original_root = tmp_path / "live-memory"
    user = _record("user", "prompt", "PRIVATE_PROMPT `memory:explicit.md`")
    router = _read(original_root / "router.md")
    elsewhere = _read(tmp_path / "other" / "idle.md", "elsewhere")
    first = _log(tmp_path / "session.jsonl", user, router, _result(), elsewhere, _result("elsewhere"))
    resumed = _log(tmp_path / "resumed.jsonl", user, router, _result())
    child = _log(tmp_path / "session" / "subagents" / "agent-test.jsonl", {
        "type": "attachment", "uuid": "child", "attachment": {
            "type": "relevant_memories", "memories": [{"path": str(original_root / "archive/delivery.md"),
                                                      "content": "PRIVATE_INJECTION"}],
        },
    }, _record("user", "sidechain", "`memory:idle.md`", isSidechain=True))
    inputs = [first, resumed, child, *(path for root in snapshots for path in root.rglob("*.md"))]
    original = [path.read_bytes() for path in inputs]
    args = (*snapshots, first, resumed, first, "--memory-root", original_root)
    event = _cli("event", *args)
    assert event == _cli("event", *snapshots, resumed, first, "--memory-root", original_root)
    assert [path.read_bytes() for path in inputs] == original
    assert event["paths"] == {
        "archive/delivery.md": ["injection"], "archive/legacy.md": ["added", "move_destination"],
        "channel_rule.md": ["note_link"], "defaults.md": ["note_link"],
        "explicit.md": ["prompt_reference"], "new.md": ["added"], "router.md": ["modified", "read"],
    }
    assert event["scope"] == sorted(event["paths"])
    assert (event["logs"], event["sessions"], event["read_errors"], event["fallback_reasons"]) == (2, 1, 0, [])
    assert "PRIVATE_" not in json.dumps(event)
    brief = _brief(tmp_path, snapshots, event)
    assert brief["mode"] == "scoped"
    assert list(brief["notes"]) == event["scope"]
    assert brief["notes"]["defaults.md"].startswith("Default")
    assert "Scoped context (7 paths)" in _cli("event", *args, json_output=False)


@pytest.mark.parametrize(("fault", "reason"), [
    ("garbled", "log_read_errors"),
    ("partial", "unconfirmed_read"),
    ("failed", "unconfirmed_read"),
    ("missing", "missing_session_path"),
    ("traversal", "missing_session_path"),
    ("prompt_traversal", "missing_session_path"),
    ("bad_injection", "unresolved_injection"),
    ("missing_injection", "unresolved_injection"),
    ("relative_read", "unresolved_access"),
    ("bad_link", "unresolved_note_link"),
    ("outside_link", "unresolved_note_link"),
    ("ambiguous_link", "unresolved_note_link"),
    ("removed", "unpaired_removal"),
])
def test_event_conservatively_falls_back(snapshots, tmp_path, fault, reason):
    before, after = snapshots
    known = _record("user", "user", "PRIVATE_PROMPT `memory:defaults.md`")
    extra = {
        "garbled": ["{bad json"],
        "partial": [_read(after / "defaults.md")],
        "failed": [_read(after / "defaults.md"), _result(failed=True)],
        "missing": [_read(after / "missing.md"), _result()],
        "traversal": [_read(after / "../outside.md"), _result()],
        "prompt_traversal": [_record("user", "escape", "`memory:../outside.md`")],
        "bad_injection": [{"type": "attachment", "attachment": {
            "type": "relevant_memories", "memories": [{"path": str(after / "defaults.md")}, {}]}}],
        "missing_injection": [{"type": "attachment", "attachment": {"type": "nested_memory"}}],
        "relative_read": [_read("defaults.md"), _result()],
    }.get(fault, [])
    if fault == "bad_link":
        _write(after, {"router.md": "[Missing](missing.md)\n"})
    if fault == "outside_link":
        _write(after, {"router.md": "[Outside](../outside.md)\n"})
    if fault == "ambiguous_link":
        _write(after, {"archive/channel-rule.md": "Different rule.\n"})
    if fault == "removed":
        _write(before, {"deleted.md": "Only in the old snapshot.\n"})
    log = _log(tmp_path / "session.jsonl", known, *extra)
    data = _cli("event", *snapshots, log)
    assert data["scope"] is None and reason in data["fallback_reasons"]
    assert "outside.md" not in json.dumps(data)
    brief = _brief(tmp_path, snapshots, data)
    assert brief["mode"] == "full" and reason in brief["reason"]
    assert "idle.md" in brief["notes"]
    assert "Full context" in _cli("event", *snapshots, log, json_output=False)


@pytest.mark.parametrize(("tool", "target", "in_store"), [
    ("Grep", "live-memory", True),
    ("Glob", "live-memory/archive", True),
    ("Grep", "live-memory-other", False),
    ("Bash", None, True),
    ("Write", None, False),
])
def test_event_uses_structured_tool_paths_to_detect_uncertain_scope(snapshots, tmp_path, tool, target, in_store):
    root = tmp_path / "live-memory"
    calls = {
        "Grep": {"pattern": "Delivery"},
        "Glob": {"pattern": "*.md"},
        "Bash": {"command": f"cat {root / 'idle.md'}"},
        "Write": {"file_path": str(root / "new.md"), "content": "New topic.\n"},
    }
    if target is not None:
        calls[tool]["path"] = str(tmp_path / target)
    log = _log(tmp_path / "session.jsonl", _record("assistant", "search", [
        {"type": "tool_use", "name": tool, "id": "tool1", "input": calls[tool]},
    ]), _result())
    event = _cli("event", *snapshots, log, "--memory-root", root)
    brief = _brief(tmp_path, snapshots, event)
    if in_store:
        assert event["scope"] is None
        assert event["fallback_reasons"] == ["unresolved_access"]
        assert brief["mode"] == "full" and "idle.md" in brief["notes"]
    else:
        assert event["scope"] == sorted(event["paths"])
        assert event["fallback_reasons"] == []
        assert event["paths"]["new.md"] == ["added"]
        assert brief["mode"] == "scoped" and "idle.md" not in brief["notes"]
    assert "PRIVATE_RESULT" not in json.dumps(event)


def test_no_evidence_on_an_unchanged_snapshot(snapshots, tmp_path):
    _, after = snapshots
    log = _log(tmp_path / "session.jsonl", _record("user", "u", "A generic task."))
    event = _cli("event", after, after, log)
    assert event["paths"] == {}
    assert event["scope"] is None
    assert event["fallback_reasons"] == ["no_path_evidence"]


def test_generated_event_falls_back_when_target_changes(snapshots, tmp_path):
    before, after = snapshots
    log = _log(tmp_path / "session.jsonl", _read(after / "router.md"), _result())
    event = _cli("event", before, after, log)
    _write(after, {"idle.md": "Drift after event creation.\n"})
    brief = _brief(tmp_path, snapshots, event)
    assert brief["mode"] == "full"
    assert brief["reason"] == "generated event targets a different snapshot"
    assert brief["notes"]["idle.md"] == "Drift after event creation.\n"


@pytest.mark.parametrize("version", ["memory_event.v1", "memory_event.v2"])
def test_malformed_generated_event_is_an_input_error(snapshots, tmp_path, version):
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"schema_version": version, "scope": ["router.md"]}), encoding="utf-8")
    _cli("brief", *snapshots, "--event", event, rc=2)


def test_unreadable_note_produces_unknown_scope(snapshots, tmp_path):
    _, after = snapshots
    (after / "router.md").write_bytes(b"\xff")
    log = _log(tmp_path / "session.jsonl", _read(after / "router.md"), _result())
    event = _cli("event", *snapshots, log)
    assert event["scope"] is None
    assert event["fallback_reasons"] == ["unreadable_note"]


def test_invalid_session_and_missing_root_exit_two(snapshots, tmp_path):
    log = _log(tmp_path / "invalid.jsonl", "{")
    _cli("event", *snapshots, log, rc=2)
    _cli("event", *snapshots, log, "--memory-root", "../memory", rc=2)


def test_event_uses_original_windows_paths(snapshots, tmp_path):
    _, after = snapshots
    log = _log(tmp_path / "session.jsonl", _read(r"C:\project\memory\defaults.md"), _result())
    event = _cli("event", after, after, log, "--memory-root", r"C:\project\memory")
    assert event["scope"] == ["channel_rule.md", "defaults.md"]
    assert event["paths"]["defaults.md"] == ["note_link", "read"]


def test_read_through_parent_path_enters_memory_root(snapshots, tmp_path):
    _, after = snapshots
    root = tmp_path / "live"
    path = tmp_path / "other" / ".." / "live" / "idle.md"
    log = _log(tmp_path / "session.jsonl", _read(root / "defaults.md"), _result(),
               _read(path, "second"), _result("second"))
    data = _cli("event", after, after, log, "--memory-root", root)
    assert data["scope"] == ["channel_rule.md", "defaults.md", "idle.md"]


def test_unmapped_read_of_snapshot_note_falls_back(snapshots, tmp_path):
    _, after = snapshots
    log = _log(tmp_path / "session.jsonl", _read(tmp_path / "original" / "idle.md"), _result())
    event = _cli("event", *snapshots, log)
    assert event["scope"] is None
    assert event["fallback_reasons"] == ["unresolved_access"]


@pytest.mark.parametrize(("tool", "input_key", "value"), [
    ("Glob", "pattern", "{root}/**/*.md"),
    ("Bash", "command", 'cat "{root}/idle.md"'),
])
def test_unstructured_tool_input_naming_memory_root_falls_back(snapshots, tmp_path, tool, input_key, value):
    root = tmp_path / "live"
    call = {"type": "tool_use", "name": tool, "id": "tool1",
            "input": {input_key: value.format(root=root.as_posix())}}
    log = _log(tmp_path / "session.jsonl", _record("assistant", "search", [call]), _result())
    data = _cli("event", *snapshots, log, "--memory-root", root)
    assert data["scope"] is None
    assert data["fallback_reasons"] == ["unresolved_access"]


def test_wikilinks_inside_code_are_ignored(snapshots, tmp_path):
    _, after = snapshots
    _write(after, {"router.md": "See `[[ -n $X ]]`.\n\n```bash\nif [[ -f x ]]; then echo; fi\n```\n"})
    log = _log(tmp_path / "session.jsonl", _read(after / "router.md"), _result())
    data = _cli("event", *snapshots, log)
    assert data["scope"] is not None
    assert data["fallback_reasons"] == []


def test_wikilinks_resolve_unique_frontmatter_names(snapshots, tmp_path):
    old, after = snapshots
    for snapshot in (old, after):
        _write(snapshot, {"extra.md": "---\nname: deploy-policy\n---\nDeployment policy.\n"})
    _write(after, {"router.md": "See [[deploy-policy]].\n"})
    log = _log(tmp_path / "session.jsonl", _read(after / "router.md"), _result())
    data = _cli("event", *snapshots, log)
    assert data["scope"] is not None
    assert data["paths"]["extra.md"] == ["note_link"]


@pytest.mark.skipif(os.name == "nt", reason="literal POSIX filename")
def test_drift_of_literal_backslash_note_falls_back(snapshots, tmp_path):
    _, after = snapshots
    note = after / r"literal\backslash.md"
    note.write_text("A note", encoding="utf-8")
    log = _log(tmp_path / "session.jsonl", _read(note), _result())
    event = _cli("event", *snapshots, log)
    assert note.name in event["scope"]
    note.rename(after / "renamed.md")
    brief = _brief(tmp_path, snapshots, event)
    assert brief["mode"] == "full"
    assert brief["reason"] == "generated event targets a different snapshot"


def test_scope_fallback_reason_is_reported_once(snapshots, tmp_path):
    _, after = snapshots
    log = _log(tmp_path / "session.jsonl", _read(after / "defaults.md"))
    brief = _brief(tmp_path, snapshots, _cli("event", *snapshots, log))
    assert brief["mode"] == "full"
    assert "unconfirmed_read" in brief["reason"]
    assert "scope_reason" not in brief["event"]


def test_filesystem_root_requires_an_absolute_path_in_shell_input(snapshots, tmp_path):
    call = {"type": "tool_use", "name": "Bash", "id": "tool1", "input": {"command": "echo 'unrelated'"}}
    log = _log(tmp_path / "session.jsonl", _record("assistant", "shell", [call]), _result())
    data = _cli("event", *snapshots, log, "--memory-root", tmp_path.anchor)
    assert data["fallback_reasons"] == []
