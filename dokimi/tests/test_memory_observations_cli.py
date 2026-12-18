# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""CLI contracts for the memory reports documented in docs/memory.md."""

from __future__ import annotations

import copy
import io
import json
from pathlib import Path

import pytest

from dokimi import process
from dokimi.artifacts import schema_errors
from tests.cli_inprocess import run_main

FIXTURE = Path(__file__).parent / "fixtures" / "artifacts" / "memory_probe.v1.json"


def _cli(*args, exit_code=0, json_output=True):
    argv = ["memory", *map(str, args)]
    if json_output:
        argv.append("--json")
    result = run_main(argv)
    assert result.returncode == exit_code, result.stderr
    output = result.stdout
    if not json_output:
        return output
    doc = json.loads(output)
    assert doc["schema_version"] == "cli_output.v1"
    assert doc["kind"] == "memory " + args[0]
    assert doc["cost"]["calls"] == 0
    if exit_code:
        assert doc["status"] == "failed"
        assert doc["error"]["code"] == "input"
    return doc


@pytest.fixture
def store(tmp_path):
    folder = tmp_path / "snap"
    (folder / "archive").mkdir(parents=True)
    (folder / "MEMORY.md").write_bytes(b"# memory\n")
    (folder / "router.md").write_bytes(b"Use the external router.\n")
    (folder / "archive" / "idle.md").write_bytes(b"Idle channel.\n")
    return folder


def _assistant(uuid, tool, path, tool_id):
    return {"type": "assistant", "uuid": uuid, "message": {"content": [
        {"type": "tool_use", "name": tool, "id": tool_id, "input": {"file_path": str(path)}},
    ]}}


def _result(tool_id, *, failed=False):
    return {"type": "user", "uuid": f"result-{tool_id}", "message": {"content": [
        {"type": "tool_result", "tool_use_id": tool_id, "is_error": failed, "content": "PRIVATE_RESULT"},
    ]}}


def _injection(path):
    return {"type": "attachment", "uuid": "mem", "attachment": {
        "type": "nested_memory", "path": str(path), "content": "PRIVATE_INJECTION",
    }}


def _log(path, *records):
    path.write_text("\n".join(json.dumps(record) if not isinstance(record, str) else record
                             for record in records), encoding="utf-8")
    return path


def test_usage_reports_reads_injections_and_resumes(store, tmp_path):
    source = tmp_path / "old" / "memory"
    router = source / "router.md"
    good = _assistant("act", "Read", router, "t1")
    first = _log(tmp_path / "root.jsonl", good, _result("t1"), _injection(router), _injection(router),
                 _assistant("fail", "Read", router, "t2"), _result("t2", failed=True),
                 _assistant("other", "Read", tmp_path / "other" / "memory" / "router.md", "t3"),
                 _result("t3"), _assistant("write", "Write", source / "archive" / "idle.md", "t4"),
                 _result("t4"), "garbled line")
    second = _log(tmp_path / "resumed.jsonl", good, _result("t1"),
                  _assistant("unconfirmed", "Read", router, "t5"))
    subagent = tmp_path / "root" / "subagents"
    subagent.mkdir(parents=True)
    _log(subagent / "agent-synthetic.jsonl",
         _assistant("sub", "Read", source / "MEMORY.md", "s1"), _result("s1"), "{")
    before = first.read_bytes(), second.read_bytes(), (store / "router.md").read_bytes()
    opts = ("--memory-root", source)
    output = _cli("usage", store, first, second, first, *opts)["data"]
    assert output == _cli("usage", store, second, first, *opts)["data"]
    assert (output["logs"], output["sessions"], output["read_errors"]) == (2, 1, 2)
    assert output["notes"] == {
        "MEMORY.md": {"read_requests": 1, "reads": 1, "injections": 0, "sessions": 1},
        "router.md": {"read_requests": 3, "reads": 1, "injections": 1, "sessions": 1},
        "archive/idle.md": {"read_requests": 0, "reads": 0, "injections": 0, "sessions": 0},
    }
    assert output["observed_paths"] == ["MEMORY.md", "router.md"]
    assert "PRIVATE" not in json.dumps(output)
    assert before == (first.read_bytes(), second.read_bytes(), (store / "router.md").read_bytes())


def test_usage_windows_origin_and_attachment_only(store, tmp_path):
    transcript = _log(tmp_path / "first.jsonl", _injection(r"c:\Project\Memory\archive\idle.md"))
    doc = _cli("usage", store, transcript, "--memory-root", "C:/project/memory")["data"]
    assert doc["observed_paths"] == ["archive/idle.md"]
    assert doc["notes"]["archive/idle.md"]["injections"] == 1
    assert "injections=1" in _cli("usage", store, transcript, "--memory-root", "C:/project/memory",
                                  json_output=False)


def test_usage_merges_logs_by_metadata_record_id(store, tmp_path):
    boundary = {"type": "system", "subtype": "compact_boundary", "uuid": "shared"}
    router = store / "router.md"
    first = _log(tmp_path / "first.jsonl", boundary, _injection(router))
    second = _log(tmp_path / "second.jsonl", boundary, {**_injection(router), "uuid": "mem-two"})
    output = _cli("usage", store, second, first)["data"]
    assert (output["logs"], output["sessions"]) == (2, 1)
    assert output["notes"]["router.md"] == {"read_requests": 0, "reads": 0, "injections": 2, "sessions": 1}


@pytest.mark.parametrize(("index", "startup"), [
    (b"", 0),
    (b"one\ntwo", 7),
    ("память\n".encode("utf-8"), 13),
    (b"\xef\xbb\xbf" + b"a\r\n" * 200 + b"extra", 603),
    (b"a\n" * 199 + b"x" * 26_000 + b"\nmore", 25_600),
    (b"x" * 25_600, 25_600),
])
def test_budget_startup_uses_the_earlier_raw_byte_or_line_limit(store, index, startup):
    path = store / "MEMORY.md"
    path.write_bytes(index)
    doc = _cli("budget", store)
    assert not schema_errors("cli_output.v1", doc)
    assert doc["status"] == "complete"
    assert doc["cost"]["spent_usd"] == 0
    assert doc["data"] == {
        "index_present": True, "index_bytes": len(index), "startup_bytes_per_session": startup,
        "index_bytes_beyond_limit": len(index) - startup,
        "files": {"MEMORY.md": len(index), "router.md": 25, "archive/idle.md": 14},
        "observed": None,
    }
    assert path.read_bytes() == index


def test_budget_reads_only_the_bounded_index_prefix(store, monkeypatch):
    index = store / "MEMORY.md"
    content = b"x" * (25 * 1024 + 1)
    index.write_bytes(content)
    opened = []
    read_sizes = []
    original_open = Path.open

    class Prefix(io.BytesIO):
        def read(self, size=-1):
            read_sizes.append(size)
            return super().read(size)

    def record_open(path, *args, **kwargs):
        if store not in path.parents:
            return original_open(path, *args, **kwargs)
        opened.append(path)
        assert path == index, f"budget opened a note: {path}"
        return Prefix(content)

    monkeypatch.setattr(Path, "open", record_open)
    report = _cli("budget", store)["data"]
    assert opened == [index]
    assert read_sizes == [25 * 1024]
    assert report["index_bytes"] == len(content)
    assert report["index_bytes_beyond_limit"] == 1
    assert report["files"]["archive/idle.md"] == 14


@pytest.mark.parametrize("case_insensitive", [False, True])
def test_budget_uses_the_filesystem_lookup_for_the_index(store, monkeypatch, case_insensitive):
    canonical = store / "MEMORY.md"
    lowercase = store / "memory.md"
    canonical.rename(lowercase)
    original_lstat = Path.lstat

    def lookup(path):
        if path.parent == store and path.name == "MEMORY.md":
            if not case_insensitive:
                raise FileNotFoundError(path)
            return original_lstat(lowercase)
        return original_lstat(path)

    monkeypatch.setattr(Path, "lstat", lookup)
    data = _cli("budget", store)["data"]
    assert data["index_present"] is case_insensitive
    assert data["startup_bytes_per_session"] == (9 if case_insensitive else 0)
    assert data["files"]["memory.md"] == 9
    assert "MEMORY.md" not in data["files"]


def test_budget_with_no_index_and_no_logs_leaves_observed_unmeasured(store):
    (store / "MEMORY.md").unlink()
    data = _cli("budget", store)["data"]
    assert not data["index_present"]
    assert (data["index_bytes"], data["startup_bytes_per_session"], data["index_bytes_beyond_limit"]) == (0, 0, 0)
    assert data["observed"] is None
    assert "MEMORY.md: missing" in _cli("budget", store, json_output=False)


def test_budget_uses_current_sizes_for_successful_accesses_and_groups_resumed_logs(store, tmp_path):
    source = tmp_path / "original"
    router = source / "router.md"
    archive = source / "archive" / "idle.md"
    read = _assistant("read-router", "Read", router, "t1")
    first = _log(tmp_path / "one.jsonl", read, _result("t1"), _injection(archive),
                 {**_injection(router), "uuid": "router-injection"},
                 _assistant("failed", "Read", router, "t2"), _result("t2", failed=True),
                 _assistant("pending", "Read", router, "t3"), "{")
    resume = _log(tmp_path / "resume.jsonl", read, _result("t1"))
    second = _log(tmp_path / "two.jsonl", _assistant("read-index", "Read", source / "MEMORY.md", "t4"),
                  _result("t4"))
    inputs = [first, resume, second, *(path for path in store.rglob("*.md"))]
    before = [path.read_bytes() for path in inputs]
    report = _cli("budget", store, first, resume, second, first, "--memory-root", source)["data"]
    assert report == _cli("budget", store, second, resume, first, "--memory-root", source)["data"]
    assert report["observed"] == {
        "logs": 3, "sessions": 2, "read_errors": 1, "startup_bytes": 18,
        "accesses_without_snapshot_size": 0,
        "on_demand_full_file_bytes": 73,
        "on_demand_by_path": {"MEMORY.md": 9, "router.md": 50, "archive/idle.md": 14},
    }
    assert "PRIVATE" not in json.dumps(report)
    text = _cli("budget", store, first, resume, second, "--memory-root", source, json_output=False)
    assert "On demand: 73 bytes using full file sizes" in text
    assert "Read errors: 1" in text
    assert before == [path.read_bytes() for path in inputs]


def test_budget_counts_confirmed_access_without_a_snapshot_size(store, tmp_path):
    source = tmp_path / "original"
    deleted = source / "old.md"
    injection = _injection(deleted)
    first = _log(tmp_path / "one.jsonl", _assistant("deleted", "Read", deleted, "old"), _result("old"),
                 injection, injection,
                 _assistant("failed", "Read", source / "failed.md", "bad"), _result("bad", failed=True),
                 _assistant("pending", "Read", source / "pending.md", "pending"),
                 _assistant("read", "Read", source / "router.md", "kept"), _result("kept"),
                 _assistant("outside", "Read", tmp_path / "outside.md", "other"), _result("other"),
                 _assistant("parent", "Read", source / ".." / "escape.md", "escape"), _result("escape"))
    opts = ("--memory-root", source)
    data = _cli("budget", store, first, *opts)["data"]
    observed = data["observed"]
    assert observed["accesses_without_snapshot_size"] == 2
    assert observed["on_demand_full_file_bytes"] == 25
    assert observed["on_demand_by_path"] == {"router.md": 25}
    assert observed["read_errors"] == 0
    assert "old.md" not in json.dumps(data)
    text = _cli("budget", store, first, *opts, json_output=False)
    assert "Accesses without snapshot size: 2" in text

    usage = _cli("usage", store, first, *opts)["data"]
    assert "accesses_without_snapshot_size" not in usage
    assert usage["observed_paths"] == ["router.md"]


def test_budget_text_breaks_out_on_demand_bytes_for_each_file(store, tmp_path):
    router = store / "router.md"
    transcript = _log(tmp_path / "twice.jsonl", _assistant("one", "Read", router, "first"), _result("first"),
                      _assistant("two", "Read", router, "second"), _result("second"))
    text = _cli("budget", store, transcript, json_output=False)
    assert "'router.md'  25 bytes  On demand: 50 bytes" in text
    assert "'archive/idle.md'  14 bytes  On demand: 0 bytes" in text
    assert "On demand:" not in _cli("budget", store, json_output=False)


def test_budget_counts_startup_only_for_top_level_sessions(store, tmp_path):
    read = _assistant("agent-read", "Read", store / "router.md", "tool")
    result = _result("tool")
    first = _log(tmp_path / "agent.jsonl", {**read, "isSidechain": True}, {**result, "isSidechain": True})
    resume = _log(tmp_path / "agent-resume.jsonl", {**read, "isSidechain": True}, {**result, "isSidechain": True})
    only_agent = _cli("budget", store, first, resume)["data"]["observed"]
    assert only_agent["sessions"] == 0
    assert only_agent["startup_bytes"] == 0
    assert only_agent["on_demand_by_path"] == {"router.md": 25}
    assert _cli("usage", store, first, resume)["data"]["sessions"] == 1

    parent = _log(tmp_path / "parent.jsonl", {**read, "isSidechain": True},
                  {"type": "user", "message": {"content": "A top-level request."}})
    with_parent = _cli("budget", store, first, resume, parent)["data"]["observed"]
    assert with_parent["sessions"] == 1
    assert with_parent["startup_bytes"] == 9
    assert with_parent["on_demand_by_path"] == {"router.md": 25}


@pytest.mark.parametrize(("repository", "message"), [
    (False, "no MEMORY.md and no *.md files"),
    (True, "looks like a repository"),
])
def test_budget_rejects_a_directory_without_memory(tmp_path, repository, message):
    if repository:
        (tmp_path / ".git").mkdir()
        (tmp_path / "README.md").write_bytes(b"# Unrelated repository\n")
    error = _cli("budget", tmp_path, exit_code=2)["error"]
    assert message in error["message"]


def test_budget_rejects_invalid_snapshot_and_log_paths(store, tmp_path):
    missing = tmp_path / "missing"
    assert "cannot read snapshot" in _cli("budget", missing, exit_code=2)["error"]["message"]
    assert str(missing) in _cli("budget", store, missing, exit_code=2)["error"]["message"]
    no_logs = _cli("budget", store, "--memory-root", store, exit_code=2)
    assert "--memory-root requires session logs" in no_logs["error"]["message"]
    first = _log(tmp_path / "session.jsonl", {})
    invalid = _cli("budget", store, first, "--memory-root", "relative", exit_code=2)
    assert "--memory-root must be an absolute path" in invalid["error"]["message"]


def test_usage_counts_distinct_paths_in_relevant_memories(store, tmp_path):
    paths = [store / "router.md", store / "archive" / "idle.md", store / "router.md",
             tmp_path / "other" / "router.md"]
    transcript = _log(tmp_path / "relevant.jsonl", {
        "type": "attachment", "uuid": "relevant", "attachment": {
            "type": "relevant_memories", "fromTools": ["Read"],
            "memories": [{"path": str(path), "content": "PRIVATE_MEMORY"} for path in paths]
            + [{"path": 17}, None],
        },
    })
    output = _cli("usage", store, transcript)["data"]
    assert output["observed_paths"] == ["archive/idle.md", "router.md"]
    assert output["notes"]["router.md"]["injections"] == 1
    assert output["notes"]["archive/idle.md"]["injections"] == 1
    assert "PRIVATE_MEMORY" not in json.dumps(output)


def test_usage_matches_original_and_resolved_snapshot_ancestors(store, tmp_path):
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(store.parent, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"cannot create directory symlink: {error}")
    snapshot = alias / store.name
    transcript = _log(tmp_path / "alias.jsonl", _injection(snapshot / "router.md"),
                      _assistant("read", "Read", store.resolve() / "router.md", "one"),
                      _result("one"))
    counts = _cli("usage", snapshot, transcript)["data"]["notes"]["router.md"]
    assert counts == {"read_requests": 1, "reads": 1, "injections": 1, "sessions": 1}


@pytest.mark.parametrize("relative", ["memory", "../memory", "/memory/../other", ""])
def test_usage_bad_source(store, tmp_path, relative):
    transcript = _log(tmp_path / "test.jsonl", _injection(store / "router.md"))
    assert "absolute path" in _cli("usage", store, transcript, "--memory-root", relative,
                                   exit_code=2)["error"]["message"]


def test_usage_refuses_unusable_logs(store, tmp_path):
    broken = _log(tmp_path / "broken.jsonl", "not a log")
    for path in (broken, tmp_path / "absent.jsonl"):
        assert str(path) in _cli("usage", store, path, exit_code=2)["error"]["message"]


def test_usage_reads_children_of_metadata_only_logs_and_counts_malformed_results(store, tmp_path):
    log = _log(tmp_path / "root.jsonl", {"type": "system", "subtype": "compact_boundary", "uuid": "meta"})
    assert _cli("usage", store, log)["data"]["observed_paths"] == []
    directory = tmp_path / "root" / "subagents"
    directory.mkdir(parents=True)
    invalid = _result("bad")
    invalid["message"]["content"][0]["is_error"] = None
    _log(directory / "agent-synthetic.jsonl", _assistant("a", "Read", store / "router.md", "good"),
         _result("good"), _assistant("b", "Read", store / "router.md", "bad"), invalid)
    result = _cli("usage", store, log)["data"]
    assert result["read_errors"] == 1
    assert result["notes"]["router.md"] == {"read_requests": 2, "reads": 1, "injections": 0, "sessions": 1}


def _git(repo, *args):
    result = process.git("-C", str(repo), *args)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_ground_checks_git_and_skips_examples_and_remote_by_default(store, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    (repo / "tracked.txt").write_text("hi\n", encoding="utf-8")
    (repo / "has a (space).txt").touch()
    (repo / "a&b.md").touch()
    (repo / "a(b).md").touch()
    (repo / "literal#mark.md").touch()
    _git(repo, "add", "tracked.txt", "has a (space).txt", "a&b.md", "a(b).md", "literal#mark.md")
    _git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com",
         "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
    sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "branch", "deadbeef")
    (repo / "untracked.txt").touch()
    (store / "router.md").write_text(
        f"---\nname: Synthetic\n---\n[tracked](repo:tracked.txt)\ncommit:{sha}\n"
        "[untracked](repo:untracked.txt)\nrepo:../tracked.txt\ncommit:deadbeef\n"
        "https://github.com/octocat/hello-world/pull/1 is open.\n"
        "[with spaces](<repo:has a (space).txt>)\n"
        "[escaped](repo:a&amp;b.md)\n"
        "[balanced](repo:a(b).md)\n"
        "`repo:example.txt`\n\n```\nrepo:example2.txt\n```\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(process, "run", lambda *_a, **_k: pytest.fail("unexpected network process"))
    doc = _cli("ground", store, "--repo", repo)["data"]
    assert doc["commit"] == sha
    assert doc["counts"] == {"stale": 1, "unverifiable": 2}
    checks = doc["notes"]["router.md"]["references"]
    assert [(check["line"], check["verdict"]) for check in checks] == [
        (4, "live"), (5, "live"), (6, "stale"), (7, "unverifiable"), (8, "unverifiable"), (9, "unverifiable"),
        (10, "live"), (11, "live"), (12, "live"),
    ]
    assert [check["observed"] for check in checks[2:6]] == [
        "absent at HEAD", "invalid repo-relative path", "commit unavailable locally", "GitHub lookup disabled",
    ]
    assert "absent at HEAD" in _cli("ground", store, "--repo", repo, json_output=False)
    (store / "router.md").write_text(
        "[fragment](repo:tracked.txt#install)\n"
        "[encoded](repo:has%20a%20%28space%29.txt)\n"
        "[literal hash](repo:literal%23mark.md#section)\n"
        "[outside](repo:%2e%2e/tracked.txt#install)\n",
        encoding="utf-8",
    )
    references = _cli("ground", store, "--repo", repo)["data"]["notes"]["router.md"]["references"]
    assert [(check["target"], check["verdict"]) for check in references] == [
        ("tracked.txt", "live"), ("has a (space).txt", "live"),
        ("literal#mark.md", "live"), ("../tracked.txt", "unverifiable"),
    ]


def _tracked_repo(tmp_path, *names):
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    _git(repo, "init")
    for name in names:
        (repo / name).touch()
    _git(repo, "add", *names)
    _git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com",
         "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
    return repo


@pytest.mark.parametrize("prose", [
    "Setup lives in repo:docs/setup.md: run it.", "See repo:docs/setup.md; it is current.",
    "Is it repo:docs/setup.md?", "Read repo:docs/setup.md!", "The file \"repo:docs/setup.md\" is current.",
    "The file 'repo:docs/setup.md' is current.",
])
def test_ground_a_tracked_path_before_prose_punctuation_is_live(store, tmp_path, prose):
    repo = _tracked_repo(tmp_path, "docs/setup.md")
    (store / "router.md").write_text(prose + "\n", encoding="utf-8")
    checks = _cli("ground", store, "--repo", repo)["data"]["notes"]["router.md"]["references"]
    assert [(check["target"], check["verdict"]) for check in checks] == [("docs/setup.md", "live")]


def test_ground_reads_definition_and_autolink_destinations_as_links(store, tmp_path):
    repo = _tracked_repo(tmp_path, "docs/setup.md", "docs/setup guide.md")
    (store / "router.md").write_text(
        "See [setup][s] and [guide][g].\n\n"
        "[s]: repo:docs/setup.md#install\n"
        "[g]: repo:docs/setup%20guide.md \"Guide\"\n"
        "<repo:docs/setup.md#install>\n",
        encoding="utf-8",
    )
    checks = _cli("ground", store, "--repo", repo)["data"]["notes"]["router.md"]["references"]
    assert [(check["target"], check["verdict"]) for check in checks] == [
        ("docs/setup.md", "live"), ("docs/setup guide.md", "live"), ("docs/setup.md", "live"),
    ]


def test_ground_online_deduplicates_and_distinguishes_state_and_visibility(store, monkeypatch):
    (store / "router.md").write_text(
        "[PR](https://github.com/owner/repo/pull/1?tab=files#discussion_r9 \"Review\") is open.\n"
        "https://github.com/owner/repo/pull/1 is merged.\n"
        "https://github.com/owner/repo/issues/2\n"
        "https://github.com/owner/repo/issues/3\n"
        "https://github.com/owner/repo/issues/4\n"
        "https://github.com/owner/repo/issues/5\nrepo:docs/setup.md\n",
        encoding="utf-8",
    )
    responses = iter([
        process.reply('{"state":"closed","merged":true}'),
        process.reply('{"state":"closed"}'),
        process.reply("not JSON"),
        process.reply('{"state":"weird"}'),
        process.reply(returncode=1),
    ])
    runner = process.FakeRunner(lambda _call: next(responses))
    monkeypatch.setattr(process, "run", runner)
    data = _cli("ground", store, "--gh")["data"]
    checks = data["notes"]["router.md"]["references"]
    assert [c["verdict"] for c in checks] == [
        "stale", "live", "live", "unverifiable", "unverifiable", "unverifiable", "unverifiable",
    ]
    assert [c["observed"] for c in checks[:3]] == ["merged", "merged", "closed"]
    assert checks[-1]["observed"] == "no repository supplied"
    assert [call.argv[-1] for call in runner.calls] == [
        "repos/owner/repo/pulls/1", "repos/owner/repo/issues/2", "repos/owner/repo/issues/3",
        "repos/owner/repo/issues/4", "repos/owner/repo/issues/5",
    ]


def test_ground_missing_gh_and_bad_repo(store, tmp_path, monkeypatch):
    keys = "https://github.com/owner/repo/issues/1"
    (store / "router.md").write_text(keys, encoding="utf-8")
    missing = _cli("ground", store, "--repo", tmp_path / "missing", exit_code=2)
    assert "--repo" in missing["error"]["message"]

    def absent(*_args, **_kwargs):
        raise FileNotFoundError("gh")

    monkeypatch.setattr(process, "run", absent)
    doc = _cli("ground", store, "--gh")["data"]
    assert doc["notes"]["router.md"]["references"][0]["observed"] == "GitHub state unavailable"


@pytest.mark.parametrize("leaf", ["ground", "usage"])
def test_snapshot_links_are_input_errors(store, tmp_path, leaf):
    outside = tmp_path / "external.txt"
    outside.write_text("PRIVATE", encoding="utf-8")
    try:
        (store / "archive" / "outside.md").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks not available")
    log = _log(tmp_path / "test.jsonl", _injection(store / "router.md"))
    result = _cli(leaf, store, *([log] if leaf == "usage" else []), exit_code=2)
    assert "outside.md" in result["error"]["message"]
    assert "PRIVATE" not in json.dumps(result)


def test_probe_compares_paired_trials(tmp_path):
    doc = json.loads(FIXTURE.read_bytes())
    second = copy.deepcopy(doc["trials"][0])
    second["case"] = "a-independent"
    second["before"]["fact"] = None
    second["after_full"]["task_passed"] = False
    doc["trials"].append(second)
    path = tmp_path / "paired.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    before = path.read_bytes()
    out = _cli("probe", path)["data"]
    assert out["trial_count"] == out["case_count"] == 2
    assert out["arms"]["before"] == {
        "trials": 2, "recalled": 1, "task_passed": 2, "input_tokens": 180, "output_tokens": 24,
    }
    first, second = out["trials"]
    assert first["case"] == "a-independent" and first["recall_lost"] == []
    assert first["task_regressions"] == ["after_full", "after_brief"]
    assert second["recall_lost"] == ["after_brief"] == second["task_regressions"]
    assert "after_brief  recall=0/2  tasks=0/2" in _cli("probe", path, json_output=False)
    assert before == path.read_bytes()


@pytest.mark.parametrize("invalid", ["duplicate", "changed_expected", "missing_arm", "negative_tokens", "nan",
                                     "not-json", "wrong_type", "blanks", "wrong_version"])
def test_probe_input_errors(tmp_path, invalid):
    doc = json.loads(FIXTURE.read_bytes())
    trial = doc["trials"][0]
    if invalid == "duplicate":
        doc["trials"].append(trial)
    elif invalid == "changed_expected":
        doc["trials"].append({**trial, "repeat": 2, "expected_fact": "silver"})
    elif invalid == "missing_arm":
        del trial["after_full"]
    elif invalid == "negative_tokens":
        trial["before"]["input_tokens"] = -1
    elif invalid == "nan":
        trial["before"]["input_tokens"] = float("nan")
    elif invalid == "wrong_type":
        trial["before"]["task_passed"] = 1
    elif invalid == "blanks":
        trial["expected_fact"] = " "
    elif invalid == "wrong_version":
        doc["schema_version"] = "memory_probe.v2"
    path = tmp_path / "bad.json"
    path.write_text("{" if invalid == "not-json" else json.dumps(doc), encoding="utf-8")
    out = _cli("probe", path, exit_code=2)
    assert str(path) in out["error"]["message"]


def test_usage_matches_original_snapshot_by_default(store, tmp_path):
    path = store.resolve() / "archive" / "idle.md"
    other_type = _injection(path)
    other_type["attachment"]["type"] = "file"
    transcript = _log(tmp_path / "own.jsonl", _assistant("read", "Read", path, "one"),
                      _result("one"), other_type)
    cli_report = _cli("usage", store, transcript)["data"]
    assert cli_report["read_errors"] == 0
    assert cli_report["notes"]["archive/idle.md"] == {
        "read_requests": 1, "reads": 1, "injections": 0, "sessions": 1,
    }


def test_ground_a_verified_note_is_live_and_a_bad_target_is_unverifiable(store, monkeypatch):
    (store / "router.md").write_text("https://github.com/owner/repo/issues/1 is open\n", encoding="utf-8")
    (store / "MEMORY.md").write_text(
        "https://github.com/owner/../issues/1\nrepo:C:/outside.md\n",
        encoding="utf-8",
    )
    runner = process.FakeRunner(lambda _call: process.reply('{"state":"open"}'))
    monkeypatch.setattr(process, "run", runner)
    data = _cli("ground", store, "--gh")["data"]
    assert len(runner.calls) == 1
    assert data["notes"]["router.md"]["verdict"] == "live"
    assert data["notes"]["MEMORY.md"]["references"] == [{
        "line": 2, "kind": "file", "target": "C:/outside.md", "expected": None,
        "verdict": "unverifiable", "observed": "invalid repo-relative path",
    }]


def test_unreadable_memory_topic_is_input_error(store, monkeypatch):
    real_read = Path.read_text

    def unreadable(path, *args, **kwargs):
        if path == store / "router.md":
            raise PermissionError("synthetic denial")
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", unreadable)
    assert "router.md: unreadable" in _cli("ground", store, exit_code=2)["error"]["message"]
