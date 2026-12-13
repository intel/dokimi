# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Exercise the snapshot commands and exit codes in docs/memory.md through cli.main."""

import json
import os

import pytest

from dokimi.artifacts import schema_errors
from tests.cli_inprocess import run_main

STABLE = {
    "MEMORY.md": b"# Memory\n",
    "archive/sub/history.MD": b"Archived context\n",
    "defaults.md": b"Use the green channel.\n",
}
BEFORE = {**STABLE, "legacy.md": b"Keep this detail.\r\n", "gone.md": b"Old detail\n", "router.md": b"Reroute.\r\n"}
AFTER = {
    **STABLE,
    "router.md": b"Reroute.\n",
    "defaults-copy.md": STABLE["defaults.md"],
    "archive/legacy.md": BEFORE["legacy.md"],
    "archive/second.md": BEFORE["legacy.md"],
}


@pytest.fixture
def snapshots(tmp_path):
    for name, notes in (("before", BEFORE), ("after", AFTER)):
        root = tmp_path / name
        for relative, content in notes.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        (root / "metadata.txt").write_bytes(b"ignored")
        (root / "empty.md").mkdir()
    return tmp_path / "before", tmp_path / "after"


def _json_file(tmp_path, name, payload):
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _cli(command, snapshots, *options, use_json=True):
    argv = ["memory", command, *map(str, (*snapshots, *options))]
    return run_main([*argv, "--json"] if use_json else argv)


def _result(run, kind, code=0):
    assert run.returncode == code, (run.stdout, run.stderr)
    assert not run.stderr
    document = json.loads(run.stdout)
    assert not schema_errors("cli_output.v1", document)
    assert document["kind"] == f"memory {kind}"
    assert document["status"] == ("failed" if code else "complete")
    assert document["cost"]["calls"] == 0
    assert document["cost"]["spent_usd"] == 0
    assert document["artifacts"] is None
    if code == 2:
        assert document["next"][0]["argv"] == ["dokimi", "memory", kind, "--help"]
    else:
        assert document["next"] == []
    return document


def test_diff_shows_path_changes_and_all_move_candidates(snapshots):
    report = _result(_cli("diff", snapshots), "diff")
    assert report["verdict"] is None
    assert report["data"] == {
        "added": ["archive/legacy.md", "archive/second.md", "defaults-copy.md"],
        "modified": ["router.md"],
        "removed": ["gone.md", "legacy.md"],
        "moved": {"legacy.md": ["archive/legacy.md", "archive/second.md"]},
        "protected": {},
    }


def test_protection_distinguishes_same_path_exact_relocation_and_review(tmp_path, snapshots):
    protect = _json_file(tmp_path, "paths.json", ["router.md", "legacy.md", "defaults.md", "gone.md", "router.md"])
    report = _result(_cli("diff", snapshots, "--protect", protect), "diff", 1)
    assert report["verdict"] == "fail"
    assert "needs review" in report["reason"]
    assert report["error"] is None
    assert report["data"]["protected"] == {
        "defaults.md": {"status": "unchanged", "paths": ["defaults.md"]},
        "gone.md": {"status": "review", "paths": []},
        "legacy.md": {"status": "relocated", "paths": ["archive/legacy.md", "archive/second.md"]},
        "router.md": {"status": "review", "paths": []},
    }
    text = _cli("diff", snapshots, "--protect", protect, use_json=False)
    assert text.returncode == 1
    assert "Possible destinations for legacy.md: archive/legacy.md, archive/second.md" in text.stdout
    assert "Protected router.md: review" in text.stdout

    protect = _json_file(tmp_path, "paths.json", ["defaults.md", "legacy.md"])
    report = _result(_cli("diff", snapshots, "--protect", protect), "diff")
    assert report["verdict"] == "pass"


def test_protection_can_find_the_old_content_of_a_modified_path(tmp_path, snapshots):
    _, after = snapshots
    (after / "archive" / "router.md").write_bytes(BEFORE["router.md"])
    protect = _json_file(tmp_path, "paths.json", ["router.md"])
    report = _result(_cli("diff", snapshots, "--protect", protect), "diff")
    assert report["verdict"] == "pass"
    assert report["data"]["protected"]["router.md"] == {"status": "relocated", "paths": ["archive/router.md"]}
    assert "router.md" in report["data"]["modified"]
    assert "router.md" not in report["data"]["moved"]


def test_identical_snapshots_and_explicit_empty_inputs(tmp_path, snapshots):
    old, _ = snapshots
    protect = _json_file(tmp_path, "paths.json", [])
    diff = _result(_cli("diff", (old, old), "--protect", protect), "diff")
    assert diff["verdict"] == "pass"
    assert diff["data"] == {"added": [], "modified": [], "removed": [], "moved": {}, "protected": {}}

    event = _json_file(tmp_path, "event.json", {"scope": [], "note": "A new fact"})
    brief = _result(_cli("brief", (old, old), "--event", event), "brief")
    assert brief["data"] == {
        "mode": "scoped",
        "reason": "event scope is empty",
        "event": {"scope": [], "note": "A new fact"},
        "changed_paths": [],
        "missing_paths_for_review": [],
        "moved": {},
        "notes": {},
        "file_count": 0,
        "payload_bytes": 10,
    }


def test_scoped_brief_includes_unchanged_dependencies_and_is_read_only(tmp_path, snapshots, monkeypatch):
    event_data = {"scope": ["archive/legacy.md", "defaults.md"], "note": "Révision"}
    event = _json_file(tmp_path, "event.json", event_data)
    protect = _json_file(tmp_path, "paths.json", ["legacy.md"])
    files = {root / name for root, notes in zip(snapshots, (BEFORE, AFTER), strict=True) for name in (*notes, "metadata.txt")}
    files.update([event, protect])
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in files}
    monkeypatch.setenv("DOKIMI_RUN_ID", "memory-fixture")
    brief = _cli("brief", snapshots, "--event", event)
    diff = _cli("diff", snapshots, "--protect", protect)
    assert brief.stdout == _cli("brief", snapshots, "--event", event).stdout
    assert diff.stdout == _cli("diff", snapshots, "--protect", protect).stdout
    report = _result(brief, "brief")["data"]
    expected_paths = ("archive/legacy.md", "defaults-copy.md", "defaults.md", "router.md")
    assert report["mode"] == "scoped" and report["reason"] == "event scope is available"
    assert report["event"] == event_data
    assert report["changed_paths"] == ["archive/legacy.md", "archive/second.md", "defaults-copy.md", "router.md"]
    assert report["missing_paths_for_review"] == ["gone.md", "legacy.md"]
    assert report["moved"] == {"legacy.md": ["archive/legacy.md", "archive/second.md"]}
    assert list(report["notes"]) == list(expected_paths)
    assert report["notes"] == {path: AFTER[path].decode("utf-8") for path in expected_paths}
    assert report["file_count"] == len(expected_paths)
    assert report["payload_bytes"] == len(event_data["note"].encode()) + sum(len(AFTER[path]) for path in expected_paths)
    text = _cli("brief", snapshots, "--event", event, use_json=False)
    assert text.returncode == 0
    assert f"{report['file_count']} files, {report['payload_bytes']} payload bytes" in text.stdout
    assert "Mode scoped" in text.stdout and "Révision" in text.stdout and "## defaults.md" in text.stdout
    assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in files} == before
    assert set(tmp_path.rglob("*")) == files | {tmp_path / rel for rel in (
        "before", "before/archive", "before/archive/sub", "before/empty.md",
        "after", "after/archive", "after/archive/sub", "after/empty.md",
    )}


@pytest.mark.parametrize(("event", "reason"), [
    pytest.param(None, "no event supplied", id="no-event"),
    pytest.param({}, "scope is unknown", id="no-scope"),
    pytest.param({"scope": None}, "scope is unknown", id="null-scope"),
    pytest.param({"scope": ["unknown.md"]}, "unknown.md", id="missing-dependency"),
    pytest.param({"scope": ["legacy.md"]}, "legacy.md", id="moved-dependency"),
])
def test_brief_full_fallback_includes_index_and_archive(tmp_path, snapshots, event, reason):
    options = [] if event is None else ["--event", _json_file(tmp_path, "event.json", event)]
    report = _result(_cli("brief", snapshots, *options), "brief")["data"]
    assert report["mode"] == "full" and reason in report["reason"]
    assert report["event"] == event
    assert report["notes"] == {path: data.decode("utf-8") for path, data in AFTER.items()}
    assert report["file_count"] == len(AFTER)
    assert report["payload_bytes"] == sum(map(len, AFTER.values()))


def test_empty_scope_uses_only_path_changes(tmp_path, snapshots):
    event = _json_file(tmp_path, "event.json", {"scope": []})
    report = _result(_cli("brief", snapshots, "--event", event), "brief")["data"]
    assert report["mode"] == "scoped"
    assert list(report["notes"]) == ["defaults-copy.md", "router.md"]


def test_a_modified_path_holding_removed_bytes_is_a_move_destination(tmp_path):
    for name, notes in (("before", {"a.md": b"Y\n", "b.md": b"Z\n"}), ("after", {"b.md": b"Y\n"})):
        (tmp_path / name).mkdir()
        for relative, content in notes.items():
            (tmp_path / name / relative).write_bytes(content)
    snapshots = (tmp_path / "before", tmp_path / "after")
    diff = _result(_cli("diff", snapshots), "diff")["data"]
    assert diff["modified"] == ["b.md"] and diff["moved"] == {"a.md": ["b.md"]}
    for scope, notes in (([], {}), (["b.md"], {"b.md": "Y\n"})):
        event = _json_file(tmp_path, "event.json", {"scope": scope})
        assert _result(_cli("brief", snapshots, "--event", event), "brief")["data"]["notes"] == notes


@pytest.mark.parametrize(("command", "flag", "payload", "reason"), [
    ("brief", "--event", "null", "expected an object"),
    ("brief", "--event", "{", "Expecting property name"),
    ("brief", "--event", '{"note": null}', "expected a string"),
    ("brief", "--event", r'{"note": "\ud800"}', "expected UTF-8 text"),
    ("brief", "--event", '{"scope": "defaults.md"}', "expected an array"),
    ("brief", "--event", '{"scope": [1]}', "expected an array"),
    ("brief", "--event", '{"scope": ["../outside.md"]}', "snapshot-relative"),
    ("brief", "--event", '{"scope": ["/outside.md"]}', "snapshot-relative"),
    ("brief", "--event", r'{"scope": ["archive\\legacy.md"]}', "snapshot-relative"),
    ("diff", "--protect", '["C:outside.md"]', "snapshot-relative"),
    ("diff", "--protect", '["archive/../../outside.md"]', "snapshot-relative"),
    ("diff", "--protect", '[""]', "snapshot-relative"),
    ("diff", "--protect", r'["defaults.md\u0000"]', "snapshot-relative"),
    ("diff", "--protect", "null", "expected an array"),
    ("diff", "--protect", "", "Expecting value"),
    ("diff", "--protect", '["typo.md"]', "unknown BEFORE paths"),
])
def test_bad_inputs_are_usage_errors(tmp_path, snapshots, command, flag, payload, reason):
    path = tmp_path / "input.json"
    path.write_text(payload, encoding="utf-8")
    report = _result(_cli(command, snapshots, flag, path), command, 2)
    assert report["verdict"] is None and report["data"] is None
    assert report["error"]["code"] == "input"
    assert flag in report["error"]["message"]
    assert path.name in report["error"]["message"]
    assert reason in report["error"]["message"]


@pytest.mark.parametrize(("root", "reason"), [("", "no directory"), ("absent", "absent"), ("file", "not a directory")])
def test_bad_snapshot_root(tmp_path, snapshots, root, reason):
    (tmp_path / "file").touch()
    before, _ = snapshots
    report = _result(_cli("diff", (before, tmp_path / root if root else "")), "diff", 2)
    assert reason in report["error"]["message"]


def test_unlistable_archive_is_reported(snapshots):
    before, after = snapshots
    archive = after / "archive"
    archive.chmod(0o111)
    try:
        try:
            list(archive.iterdir())
        except PermissionError:
            pass
        else:
            pytest.skip("permissions allow listing this directory")
        report = _result(_cli("diff", (before, after)), "diff", 2)
        assert str(archive) in report["error"]["message"]
    finally:
        archive.chmod(0o700)


@pytest.mark.parametrize("link_type", ["note", "directory", "root"])
def test_snapshots_refuse_symlinks(tmp_path, snapshots, link_type):
    before, after = snapshots
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.md"
    secret.write_bytes(b"This is outside the snapshot.")
    link = after / "linked.md" if link_type == "note" else (tmp_path if link_type == "root" else after) / "linked"
    try:
        link.symlink_to(secret if link_type == "note" else outside, target_is_directory=link_type != "note")
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"cannot create a symlink: {exc}")
    out = _cli("brief", (before, link if link_type == "root" else after))
    report = _result(out, "brief", 2)
    assert "symbolic links" in report["error"]["message"] and link.name in report["error"]["message"]
    assert "This is outside the snapshot." not in out.stdout


def test_diff_preserves_raw_bytes_but_brief_requires_utf8(snapshots):
    _, after = snapshots
    (after / "invalid.md").write_bytes(b"\xff")
    draft = _result(_cli("brief", snapshots), "brief", 2)
    assert "invalid.md" in draft["error"]["message"] and "UTF-8" in draft["error"]["message"]
    diff = _result(_cli("diff", snapshots), "diff")
    assert "invalid.md" in diff["data"]["added"]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires POSIX FIFOs")
def test_snapshot_refuses_nonregular_markdown(snapshots):
    _, after = snapshots
    os.mkfifo(after / "pipe.md")
    report = _result(_cli("brief", snapshots), "brief", 2)
    assert "pipe.md" in report["error"]["message"] and "regular Markdown file" in report["error"]["message"]


@pytest.mark.skipif(os.name != "posix", reason="Windows reserves drive and backslash spellings")
def test_inputs_can_name_literal_posix_snapshot_files(tmp_path, snapshots):
    names = ["a:notes.md", "literal\\backslash.md"]
    for root in snapshots:
        for name in names:
            (root / name).write_bytes(b"Legitimate snapshot note")
    event = _json_file(tmp_path, "event.json", {"scope": names})
    brief = _result(_cli("brief", snapshots, "--event", event), "brief")["data"]
    assert set(names) <= brief["notes"].keys()
    protect = _json_file(tmp_path, "paths.json", names)
    diff = _result(_cli("diff", snapshots, "--protect", protect), "diff")["data"]
    assert diff["protected"] == {name: {"status": "unchanged", "paths": [name]} for name in names}
