# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Exercise the installed skill's helper with the real offline Dokimi CLI."""

from contextlib import redirect_stdout
from io import StringIO
import json
import os
import shutil
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

from dokimi.cli import main as dokimi_cli

PROJECT = Path(__file__).resolve().parents[1]
BUNDLE = PROJECT / "data" / "skills" / "hermes-memory-review"


@pytest.fixture
def helper(tmp_path, monkeypatch, capsys):
    installed = tmp_path / "profile" / "skills" / BUNDLE.name
    shutil.copytree(BUNDLE, installed)
    script = installed / "scripts" / "dream.py"
    entry = runpy.run_path(str(script))["main"]

    def invoke_cli(*args, source_paths=None):
        monkeypatch.setattr(sys, "argv", ["dokimi", "memory", *map(str, args), "--json"])
        output = StringIO()
        try:
            with redirect_stdout(output):
                dokimi_cli()
        except SystemExit:
            print(output.getvalue())
            raise
        return json.loads(output.getvalue())

    # Exercise both parsers in-process; a loaded CLI can serve every step.
    monkeypatch.setitem(entry.__globals__, "cli", invoke_cli)

    def run(*args, error_code=None):
        monkeypatch.setattr(sys, "argv", [str(script), *map(str, args)])
        mask = os.umask(0o077)
        try:
            if error_code is None:
                entry()
                return json.loads(capsys.readouterr().out)
            with pytest.raises(SystemExit) as exc:
                entry()
            assert exc.value.code == error_code
            captured = capsys.readouterr()
            return captured.err + captured.out
        finally:
            os.umask(mask)

    return run


@pytest.mark.skipif(os.name != "posix", reason="Hermes helper uses POSIX file descriptors")
def test_wiki_event_and_zero_call_skip(helper, tmp_path):
    host = tmp_path / "wiki-store"
    (host / "wiki").mkdir(parents=True)
    (host / "wiki" / "rules.md").write_bytes(b"Amber route.\r\n")
    (host / "index.md").write_text("[[rules]]")
    (host / "transcripts").mkdir()
    (host / "transcripts" / "private.jsonl").write_text("private")
    snap = tmp_path / "snap"
    helper("freeze", "hermes-wiki", host, snap)
    mapping = json.loads((snap / "manifest.json").read_text())["paths"]
    assert set(mapping) == {"wiki/rules.md", "index.md"}
    assert (snap / "store" / mapping["wiki/rules.md"]).read_bytes() == b"Amber route.\r\n"
    plan = tmp_path / "plan.json"
    shared = ["--model", "amazon-bedrock/claude-haiku-5-5", "--if-changed"]
    skip = helper("propose", snap, snap, *shared, "--max-usd", "0.01", "--out", plan)
    assert skip["calls"] == 0 and not plan.exists()
    note = tmp_path / "event"
    note.write_text("Correction: use the blue route.")
    preview = helper("preview", snap, snap, *shared, "--note-file", note, "--scope", "wiki/rules.md",
                     "--protect", "index.md", "--max-output-tokens", "256")
    assert preview["data"]["brief"]["mode"] == "scoped"
    assert preview["data"]["estimate"]["calls"] == 1
    assert preview["data"]["protected_paths"] == ["provider-index.md"]
    assert helper("brief", snap, snap, "--scope", "wiki/unknown.md")["mode"] == "full"


@pytest.mark.skipif(os.name != "posix", reason="Hermes helper uses POSIX file descriptors")
def test_wiki_captures_mixed_case_markdown_and_detects_changes(helper, tmp_path):
    host = tmp_path / "wiki-store"
    (host / "wiki").mkdir(parents=True)
    (host / "notes").mkdir()
    (host / "index.md").write_text("[[rules]]")
    rules = host / "wiki" / "rules.MD"
    rules.write_bytes(b"Amber route.\r\n")
    (host / "notes" / "desk.Md").write_text("Backup desk")
    before = tmp_path / "before"
    helper("freeze", "hermes-wiki", host, before)
    mapping = json.loads((before / "manifest.json").read_text())["paths"]
    assert set(mapping) == {"index.md", "wiki/rules.MD", "notes/desk.Md"}
    assert (before / "store" / mapping["wiki/rules.MD"]).read_bytes() == b"Amber route.\r\n"

    rules.write_text("Blue route.")
    current = tmp_path / "current"
    helper("freeze", "hermes-wiki", host, current)
    report = helper("preview", before, current, "--if-changed", "--scope", "wiki/rules.MD",
                    "--model", "amazon-bedrock/claude-haiku-5-5")
    assert report["data"]["brief"]["mode"] == "scoped"
    assert report["data"]["estimate"]["calls"] == 1


@pytest.mark.skipif(os.name != "posix", reason="Hermes helper uses POSIX file descriptors")
def test_profile_keeps_original_bytes_and_rejects_linked_notes(helper, tmp_path):
    source = tmp_path / "memories"
    source.mkdir()
    (source / "MEMORY.md").write_bytes(b"a\r\n")
    user = source / "USER.md"
    user.write_text("standing preference")
    before = tmp_path / "before"
    helper("freeze", "hermes", source, before)
    assert (before / "store/agent-memory.md").read_bytes() == b"a\r\n"
    user.write_text("changed preference")
    current = tmp_path / "current"
    helper("freeze", "hermes", source, current)
    assert "review" in helper("diff", before, current, "--protect", "USER.md", error_code=1)
    user.unlink()
    user.symlink_to(source / "MEMORY.md")
    assert helper("freeze", "hermes", source, tmp_path / "linked", error_code=2)


@pytest.mark.parametrize("value", [
    [], None, 23, "text",
    {"layout": "hermes", "paths": {}},
    {"version": 1, "layout": "hermes"},
    {"version": 1, "paths": {}},
    {"version": 1, "layout": "unknown", "paths": {}},
    {"version": True, "layout": "hermes", "paths": {}},
])
@pytest.mark.parametrize("command", ["brief", "diff", "preview", "propose"])
def test_snapshot_commands_reject_an_unsupported_manifest(helper, tmp_path, value, command):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "manifest.json").write_text(json.dumps(value))
    args = []
    if command in ("preview", "propose"):
        args.extend(["--model", "amazon-bedrock/claude-haiku-5-5"])
    if command == "propose":
        args.extend(["--max-usd", "0.01", "--out", tmp_path / "plan.json"])

    message = helper(command, snapshot, snapshot, *args, error_code=2)
    assert message == "dokimi dream skill: unsupported snapshot manifest\n"


@pytest.mark.skipif(os.name != "posix", reason="Hermes helper uses POSIX file descriptors")
@pytest.mark.parametrize("command", ["preview", "propose"])
def test_unknown_scope_is_rejected_before_running_dokimi(helper, tmp_path, command):
    source = tmp_path / "memory"
    source.mkdir()
    (source / "MEMORY.md").write_text("private memory")
    snap = tmp_path / "snapshot"
    helper("freeze", "hermes", source, snap)
    out = tmp_path / "plan.json"
    args = ["--model", "amazon-bedrock/claude-haiku-5-5", "--if-changed", "--scope", "USR.md"]
    if command == "propose":
        args.extend(["--max-usd", "0.01", "--out", out])
    message = helper(command, snap, snap, *args, error_code=2)
    assert "unknown scope paths" in message and "USR.md" in message
    assert not out.exists()


@pytest.mark.skipif(os.name != "posix", reason="Hermes helper uses POSIX file descriptors")
@pytest.mark.parametrize("command", ["diff", "preview", "propose"])
def test_unknown_protected_paths_are_named(helper, tmp_path, command):
    source = tmp_path / "memory"
    source.mkdir()
    (source / "MEMORY.md").write_text("private memory")
    snap = tmp_path / "snapshot"
    helper("freeze", "hermes", source, snap)
    args = ["--protect", "USR.md"]
    if command != "diff":
        args.extend(["--model", "amazon-bedrock/claude-haiku-5-5"])
    if command == "propose":
        args.extend(["--max-usd", "0.01", "--out", tmp_path / "plan.json"])
    message = helper(command, snap, snap, *args, error_code=2)
    assert "unknown protected paths" in message and "USR.md" in message


@pytest.mark.skipif(os.name != "posix", reason="Hermes helper uses POSIX file descriptors")
def test_freeze_names_a_non_utf8_note(helper, tmp_path):
    source = tmp_path / "wiki-store"
    (source / "wiki").mkdir(parents=True)
    (source / "wiki" / "rules.md").write_bytes(b"caf\xe9")
    snap = tmp_path / "snapshot"
    message = helper("freeze", "hermes-wiki", source, snap, error_code=2)
    assert str(source / "wiki" / "rules.md") in message and "not UTF-8" in message
    assert not snap.exists()


@pytest.mark.skipif(os.name != "posix", reason="Hermes helper uses POSIX file descriptors")
@pytest.mark.parametrize("exit_code", [0, 1])
def test_propose_reports_host_paths_for_dokimi_operations(helper, tmp_path, monkeypatch, exit_code):
    host = tmp_path / "wiki-store"
    (host / "wiki").mkdir(parents=True)
    (host / "wiki" / "guide.md").write_text("Use the blue route.")
    removed = host / "wiki" / "removed.md"
    removed.write_text("Keep the backup route.")
    before = tmp_path / "before"
    helper("freeze", "hermes-wiki", host, before)
    removed.unlink()
    snap = tmp_path / "snapshot"
    helper("freeze", "hermes-wiki", host, snap)
    paths = json.loads((snap / "manifest.json").read_text())["paths"]
    previous_paths = json.loads((before / "manifest.json").read_text())["paths"]
    draft = {"data": {"operations": [
        {"op": "write", "path": paths["wiki/guide.md"], "reason": "update"},
        {"op": "write", "path": previous_paths["wiki/removed.md"], "reason": "restore"},
        {"op": "write", "path": "MEMORY.md", "reason": "synthetic index"},
        {"op": "write", "path": "new-topic.md", "reason": "new topic"},
    ]}}
    fake_cli = tmp_path / "fake_cli.py"
    fake_cli.write_text(
        f"import sys\nassert sys.argv[1:3] == ['memory', 'dream']\n"
        f"print({json.dumps(draft)!r})\nraise SystemExit({exit_code})\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("DOKIMI_CLI", str(fake_cli))
    run = subprocess.run(
        [sys.executable, str(BUNDLE / "scripts" / "dream.py"), "propose", str(before), str(snap),
         "--model", "amazon-bedrock/claude-haiku-5-5", "--max-usd", "0.01",
         "--out", str(tmp_path / "plan.json")],
        capture_output=True, text=True, check=False,
    )
    assert run.returncode == exit_code, run.stderr
    data = json.loads(run.stdout)["data"]
    assert data["operations"] == draft["data"]["operations"]
    assert data["source_operations"] == [
        {**operation, "source_path": source_path}
        for operation, source_path in zip(
            data["operations"], ["wiki/guide.md", "wiki/removed.md", None, None], strict=True
        )
    ]


@pytest.mark.skipif(os.name != "posix", reason="Hermes helper uses POSIX file descriptors")
def test_helper_subprocess_forwards_real_dokimi_reports_and_exit_codes(helper, tmp_path, monkeypatch):
    src = tmp_path / "memory"
    src.mkdir()
    (src / "USER.md").write_text("Original preference.")
    old = tmp_path / "before"
    helper("freeze", "hermes", src, old)
    (src / "USER.md").write_text("A changed preference.")
    cur = tmp_path / "current"
    helper("freeze", "hermes", src, cur)
    monkeypatch.setenv("DOKIMI_CLI", str(PROJECT / "cli.py"))
    script = BUNDLE / "scripts" / "dream.py"
    out = tmp_path / "plan.json"

    def run(command, *args):
        completed = subprocess.run(
            [sys.executable, str(script), command, str(old), str(cur), *args],
            capture_output=True, text=True, check=False,
        )
        return completed.returncode, json.loads(completed.stdout)

    status, data = run("diff")
    assert status == 0
    assert data["modified"] == ["user-profile.md"]
    status, report = run("diff", "--protect", "USER.md")
    assert status == 1
    assert report["verdict"] == "fail"
    status, report = run("propose", "--model", "amazon-bedrock/claude-haiku-5-5",
                         "--max-usd", "0.000001", "--out", str(out))
    assert status == 3
    assert report["data"]["estimate"]["calls"] == 1
    assert report["cost"]["calls"] == 0
    assert not out.exists()


@pytest.mark.skipif(os.name != "posix", reason="Hermes helper uses POSIX file descriptors")
def test_verify_live_detects_wiki_changes_after_review(helper, tmp_path):
    host = tmp_path / "wiki-store"
    wiki = host / "wiki"
    wiki.mkdir(parents=True)
    active = wiki / "routes.md"
    active.write_bytes(b"Primary route\r\n")
    archived = wiki / "backup.md"
    archived.write_text("Backup route")
    (host / "index.md").write_text("[[routes]] [[backup]]")
    current = tmp_path / "current"
    helper("freeze", "hermes-wiki", host, current)
    assert helper("verify-live", current, host) == {
        "status": "matches", "added": [], "removed": [], "modified": [],
    }

    replacement = wiki / "replacement.md"
    replacement.write_text("Replacement route")
    assert json.loads(helper("verify-live", current, host, error_code=1)) == {
        "status": "drift", "added": ["wiki/replacement.md"], "removed": [], "modified": [],
    }
    replacement.unlink()
    archived.unlink()
    assert json.loads(helper("verify-live", current, host, error_code=1)) == {
        "status": "drift", "added": [], "removed": ["wiki/backup.md"], "modified": [],
    }
    archived.write_text("Backup route")
    active.write_bytes(b"Primary route\n")
    assert json.loads(helper("verify-live", current, host, error_code=1)) == {
        "status": "drift", "added": [], "removed": [], "modified": ["wiki/routes.md"],
    }

    active.write_bytes(b"Concurrent edit\r\n")
    archived.unlink()
    replacement.write_text("Replacement route")
    assert json.loads(helper("verify-live", current, host, error_code=1)) == {
        "status": "drift",
        "added": ["wiki/replacement.md"],
        "removed": ["wiki/backup.md"],
        "modified": ["wiki/routes.md"],
    }
    assert active.read_bytes() == b"Concurrent edit\r\n"
    assert not archived.exists()
