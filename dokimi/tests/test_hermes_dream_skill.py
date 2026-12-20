# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Exercise the installed skill's helper with the real offline Dokimi CLI."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parents[1]
BUNDLE = PROJECT / "data" / "skills" / "dokimi-hermes-dream"


@pytest.fixture
def helper(tmp_path):
    installed = tmp_path / "profile" / "skills" / BUNDLE.name
    shutil.copytree(BUNDLE, installed)
    script = installed / "scripts" / "dream.py"

    def run(*args, ok=True):
        result = subprocess.run(
            [sys.executable, script, *args], capture_output=True, text=True,
            env={**os.environ, "DOKIMI_CLI": str(PROJECT / "cli.py")},
        )
        if ok:
            assert result.returncode == 0, result.stderr + result.stdout
            return json.loads(result.stdout)
        assert result.returncode != 0
        return result.stderr + result.stdout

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
    assert "review" in helper("diff", before, current, "--protect", "USER.md", ok=False)
    user.unlink()
    user.symlink_to(source / "MEMORY.md")
    assert helper("freeze", "hermes", source, tmp_path / "linked", ok=False)
