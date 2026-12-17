# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import hashlib
import json
import sys
from functools import partial
from pathlib import Path

import httpx
import pytest

from dokimi import cli, process
from dokimi.artifacts import load_artifact, schema_errors
from dokimi.novelty import skill_drift_sources
from dokimi.novelty.skill_drift_checks import check_pypi_wheel
from dokimi.scorecard.release_sources import EvidenceError


def _claim(quote, dependency, **fields):
    return {"statement": quote, "path": "SKILL.md", "quote": quote, "dependency": dependency, **fields}


@pytest.fixture
def case(tmp_path):
    skill = tmp_path / "skill"
    skill.mkdir()
    (skill / "SKILL.md").write_text(
        "Use the old repository.\nPass --engine.\nUse artifact number 1.\n"
        "Use legacy setup.\nBenchmark startup.\nInspect the output.\n",
        encoding="utf-8",
    )
    for path, text in {
        "old-docs.txt": "image is example/old:release\nlegacy supported",
        "new-docs.txt": "image is example/new:release",
        "help.txt": "usage: serve [--engine X]\n\n  --engine ENGINE  select engine",
        "new-help.txt": "  --help  --engine is explained in the migration guide",
        "old-registry.json": '{"artifacts": [{"id": 1}]}',
        "new-registry.json": '{"artifacts": [{"id": true}]}',
    }.items():
        (tmp_path / path).write_text(text, encoding="utf-8")
    spec = {
        "schema_version": "skill_drift_spec.v1",
        "baseline": "old",
        "targets": {
            name: {
                "version": version, "environment": "example GPU",
                "sources": {
                    "docs": {"location": f"{name}-docs.txt", "origin": f"https://example.test/{name}"},
                    "help": {"location": help_path},
                    "registry": {"location": f"{name}-registry.json"},
                },
            }
            for name, version, help_path in (("old", "1.0", "help.txt"), ("new", "2.0", "new-help.txt"))
        },
        "claims": {
            "image": _claim("Use the old repository.", "unguarded", check={
                "source": "docs", "contains": "example/old:", "contradicts": "example/new:",
            }),
            "flag": _claim("Pass --engine.", "unguarded", check={"source": "help", "option": "--engine"}),
            "artifact": _claim("Use artifact number 1.", "unguarded", check={
                "source": "registry", "json_path": ["artifacts", 0, "id"], "equals": 1,
            }),
            "legacy": _claim("Use legacy setup.", "scoped", applies_to=["old"], check={
                "source": "docs", "contains": "legacy supported",
            }),
            "performance": _claim("Benchmark startup.", "general"),
            "output": _claim("Inspect the output.", "adaptive", check={"source": "help", "option": "--help"}),
        },
    }
    return skill, spec


def _invoke(monkeypatch, argv, *, command="drift"):
    monkeypatch.setattr(sys, "argv", ["dokimi", "skill", command, *map(str, argv)])
    try:
        cli.main()
    except SystemExit as exc:
        return exc.code
    return 0


def _write_spec(skill, spec):
    path = skill.parent / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


@pytest.mark.outcome("skill-drift-claim-evidence")
def test_skill_drift_writes_evidence_and_retention(monkeypatch, capsys, case):
    skill, spec = case
    path = _write_spec(skill, spec)
    out = skill.parent / "audit.json"
    assert _invoke(monkeypatch, [path, "--skill", skill, "--out", out, "--json"]) == 1

    payload = load_artifact("skill_drift", out)
    document = json.loads(capsys.readouterr().out)
    assert schema_errors("cli_output.v1", document) == []
    assert document["data"] == payload
    assert document["verdict"] == "fail"
    assert len(payload["claims"]) == len(spec["claims"])
    assert payload["dependency"] == {
        "total": 6, "general": 1, "scoped": 1, "adaptive": 1, "unguarded": 3,
        "dependent_rate": 0.8333, "unguarded_rate": 0.6,
    }
    new = payload["targets"]["new"]
    assert new["counts"] == {"supported": 1, "contradicted": 2, "unverified": 2, "out_of_scope": 1}
    assert new["retention"] == {
        "eligible": 3, "confirmed_rate": 0.0, "supported": 0,
        "contradicted": 2, "unverified": 1, "out_of_scope": 1,
    }
    assert new["verdicts"]["artifact"]["observed"] is True
    assert new["verdicts"]["performance"]["reason"] == "no automated check declared"
    assert new["verdicts"]["image"]["source"] == "docs"
    assert new["sources"]["docs"] == {
        "location": "new-docs.txt", "origin": "https://example.test/new",
        "sha256": hashlib.sha256(b"image is example/new:release").hexdigest(),
    }
    assert payload["claims"]["output"]["span"]["start_line"] == 6


def test_skill_drift_without_http_client(case):
    skill, spec = case
    spec["targets"]["new"]["sources"]["docs"] = {"location": "https://example.test/docs"}
    archive = skill.parent / "archive"
    bootstrap = """
import sys
sys.modules["httpx"] = None
sys.argv.pop(0)
from dokimi.cli import main
main()
"""
    path = _write_spec(skill, spec)
    args = [sys.executable, "-c", bootstrap, "dokimi", "skill", "drift"]
    env = process.Env.inherit()
    collected = process.run([*args, path, "--skill", skill, "--online", "--out-dir", archive, "--json"],
                            timeout=30, env=env)
    replayed = process.run([*args, archive / "manifest.json", "--skill", skill, "--json"], timeout=30, env=env)
    assert collected.returncode == replayed.returncode == 1, (collected.stderr, replayed.stderr)
    expected = json.loads(collected.stdout)["data"]["targets"]
    replay = json.loads(replayed.stdout)["data"]["targets"]
    assert expected["old"]["verdicts"]["flag"]["status"] == "supported"
    assert "online evidence requires httpx" in expected["new"]["verdicts"]["image"]["reason"]
    assert {key: row["verdicts"] for key, row in replay.items()} == {
        key: row["verdicts"] for key, row in expected.items()
    }


def test_remote_is_opt_in_and_shared_sources_are_fetched_once(monkeypatch, capsys, case):
    skill, spec = case
    url = "https://example.test/shared"
    spec["claims"] = {key: spec["claims"][key] for key in ("image", "legacy")}
    for target in spec["targets"].values():
        target["sources"]["docs"] = {"location": url}
    path = _write_spec(skill, spec)
    reads = []
    def read_http_source(location):
        reads.append(location)
        return "image is example/old:release\nlegacy supported", 200

    monkeypatch.setattr(skill_drift_sources, "read_http_source", read_http_source)
    assert _invoke(monkeypatch, [path, "--skill", skill]) == 3
    assert reads == []
    assert "remote source requires --online" in capsys.readouterr().out
    assert _invoke(monkeypatch, [path, "--skill", skill, "--online"]) == 0
    assert reads == [url]
    assert "1/1 eligible baseline claims confirmed" in capsys.readouterr().out


@pytest.mark.parametrize("used", [True, False])
def test_offline_archive_requires_online_for_used_remote_sources(monkeypatch, capsys, case, used):
    skill, spec = case
    target = spec["targets"]["old"]
    if used:
        target["sources"]["docs"] = {"location": "https://example.test/docs"}
    else:
        target["sources"]["unused"] = {"location": "https://example.test/docs"}
    archive = skill.parent / "archive"
    output = skill.parent / "audit.json"
    argv = [_write_spec(skill, spec), "--skill", skill, "--out-dir", archive, "--out", output]
    status = _invoke(monkeypatch, argv)
    if used:
        assert status == 2
        assert "--online" in capsys.readouterr().err
        assert not archive.exists()
        assert not output.exists()
    else:
        assert status == 1
        assert (archive / "manifest.json").is_file()
        assert output.is_file()


def test_partial_evidence_stays_unverified_and_has_no_retention_baseline(monkeypatch, capsys, case):
    skill, spec = case
    spec["claims"].pop("legacy")
    old = spec["targets"]["old"]["sources"]
    new = spec["targets"]["new"]["sources"]
    old["docs"] = {"location": "https://example.test/missing"}
    old.pop("help")
    old["registry"] = {"location": "broken.json"}
    new["docs"] = {"location": "conflicting.txt"}
    new["registry"] = {"location": "no-field.json"}
    (skill.parent / "conflicting.txt").write_text("example/old: and example/new:", encoding="utf-8")
    (skill.parent / "broken.json").write_text("not JSON", encoding="utf-8")
    (skill.parent / "no-field.json").write_text('{"artifacts": [{}]}', encoding="utf-8")
    def read_http_source(location):
        assert location == "https://example.test/missing"
        raise EvidenceError("FAIL", "source does not exist", http_status=404)

    monkeypatch.setattr(skill_drift_sources, "read_http_source", read_http_source)
    path = _write_spec(skill, spec)
    assert _invoke(monkeypatch, [path, "--skill", skill, "--online", "--json"]) == 3
    data = json.loads(capsys.readouterr().out)["data"]
    new, old = data["targets"]["new"], data["targets"]["old"]
    assert new["retention"]["confirmed_rate"] is None
    assert new["verdicts"]["image"]["reason"] == "both supporting and contradicting literals were found"
    assert new["verdicts"]["artifact"]["reason"] == "JSON path did not resolve to a scalar"
    assert old["verdicts"]["flag"]["reason"] == "target has no declared source"
    assert old["sources"]["docs"]["error"] == "source does not exist"


@pytest.mark.parametrize(("edit", "error"), [
    ({"baseline": "other"}, "unknown baseline target"),
    ({"claims/image/applies_to": ["other"]}, "unknown applicable targets"),
    ({"claims/image/quote": "changed text"}, "quote must occur exactly once"),
    ({"claims/image/quote": "Use"}, "quote must occur exactly once"),
    ({"claims/image/path": "../spec.json"}, "relative path inside"),
    ({"claims/image/path": "missing.md"}, "cannot read skill source"),
    ({"targets/old/sources/docs/location": "file:///tmp/docs"}, "local path or an HTTP(S)"),
    ({"targets/old/sources/docs/origin": "docs.txt"}, "origin must be an HTTP(S)"),
])
def test_bad_input_fails_before_a_report(monkeypatch, capsys, case, edit, error):
    skill, spec = case
    for path, value in edit.items():
        *parts, field = path.split("/")
        target = spec
        for part in parts:
            target = target[part]
        target[field] = value
    out = skill.parent / "audit.json"
    assert _invoke(monkeypatch, [_write_spec(skill, spec), "--skill", skill, "--out", out]) == 2
    assert error in capsys.readouterr().err
    assert not out.exists()


@pytest.mark.parametrize("sidecar", [False, True])
def test_output_cannot_replace_an_input(monkeypatch, capsys, case, sidecar):
    skill, spec = case
    path = _write_spec(skill, spec)
    local_input = skill.parent / "new-docs.txt"
    out = local_input
    if sidecar:
        out = skill.parent / "audit.json"
        local_input.rename(out.with_suffix(".json.rejected"))
        spec["targets"]["new"]["sources"]["docs"]["location"] = "audit.json.rejected"
        _write_spec(skill, spec)
    assert _invoke(monkeypatch, [path, "--skill", skill, "--out", out]) == 2
    assert "would overwrite or remove skill drift input" in capsys.readouterr().err
    assert (out.with_suffix(".json.rejected") if sidecar else out).read_text() == "image is example/new:release"


def test_schemas_reject_ambiguous_checks():
    fixture = Path(__file__).parent / "fixtures/artifacts/skill_drift_spec.v1.json"
    spec = json.loads(fixture.read_text(encoding="utf-8"))
    spec["claims"]["image"]["check"]["option"] = "--option"
    assert schema_errors("skill_drift_spec.v1", spec)


@pytest.mark.parametrize("flag", ["--8bit", "--[no-]8bit"])
def test_digit_leading_option_in_captured_help(monkeypatch, capsys, case, flag):
    skill, spec = case
    spec["targets"].pop("new")
    spec["claims"] = {
        "flag": _claim("Pass --8bit.", "unguarded", check={"source": "help", "option": "--8bit"}),
    }
    (skill / "SKILL.md").write_text("Pass --8bit.\n", encoding="utf-8")
    (skill.parent / "help.txt").write_text(f"  {flag} VALUE  select mode\n", encoding="utf-8")

    assert _invoke(monkeypatch, [_write_spec(skill, spec), "--skill", skill, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)["data"]["targets"]["old"]["verdicts"]["flag"]
    assert result["status"] == "supported"


@pytest.mark.outcome("skill-drift-collect-replay")
def test_online_endpoint_checks_and_offline_replay(monkeypatch, capsys, case):
    skill, spec = case
    spec["claims"] = {
        "image": _claim("Use the old repository.", "unguarded", check={"source": "docs", "http_exists": True}),
    }
    targets = spec["targets"]
    targets.update({name: {"version": name, "environment": "example GPU", "sources": {}}
                    for name in ("restricted", "moved", "offline", "interrupted")})
    for name, target in targets.items():
        target["sources"]["docs"] = {"location": f"https://example.test/{name}"}
    reads = []

    class InterruptedBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"partial evidence"
            raise httpx.ReadError("connection closed")

    def respond(request):
        name = request.url.path[1:]
        reads.append(name)
        if name == "moved":
            return httpx.Response(302, headers={"Location": "/old"})
        if name == "offline":
            raise httpx.ConnectError("no connection")
        if name == "interrupted":
            return httpx.Response(200, stream=InterruptedBody())
        status = {"old": 200, "new": 404, "restricted": 403}[name]
        return httpx.Response(status, stream=httpx.ByteStream(b"captured\r\ntext\n"))

    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(respond)))
    archive = skill.parent / "archive"
    assert _invoke(monkeypatch, [_write_spec(skill, spec), "--skill", skill, "--online",
                                 "--out-dir", archive, "--json"]) == 1
    live = json.loads(capsys.readouterr().out)["data"]["targets"]
    assert {name: row["verdicts"]["image"]["status"] for name, row in live.items()} == {
        "old": "supported", "new": "contradicted", "restricted": "unverified",
        "moved": "unverified", "offline": "unverified", "interrupted": "supported",
    }
    assert live["new"]["sources"]["docs"]["http_status"] == 404
    interrupted = live["interrupted"]["sources"]["docs"]
    assert interrupted["http_status"] == 200
    assert interrupted["error"] == "could not reach source"
    assert reads == ["old", "new", "restricted", "moved", "old", "offline", "interrupted"]
    bodies = list(archive.glob("*.txt"))
    assert len(bodies) == 1  # The direct and redirected responses have the same body.
    assert bodies[0].read_bytes() == b"captured\ntext\n"
    assert _invoke(monkeypatch, [archive / "manifest.json", "--skill", skill, "--json"]) == 1
    replay = json.loads(capsys.readouterr().out)["data"]["targets"]
    assert {name: row["verdicts"] for name, row in replay.items()} == {
        name: row["verdicts"] for name, row in live.items()
    }
    assert replay["old"]["sources"]["docs"]["origin"] == targets["old"]["sources"]["docs"]["location"]
    assert len(reads) == 7
    bodies[0].write_text("edited", encoding="utf-8")
    assert _invoke(monkeypatch, [archive / "manifest.json", "--skill", skill, "--json"]) == 1
    edited = json.loads(capsys.readouterr().out)["data"]["targets"]["old"]["verdicts"]["image"]
    assert edited["reason"] == "snapshot digest does not match the manifest"


def test_snapshot_publication_failure_removes_incomplete_archive(monkeypatch, capsys, case):
    skill, spec = case
    archive = skill.parent / "archive"

    def fail(path, data):
        raise OSError("cannot publish manifest")

    monkeypatch.setattr(skill_drift_sources, "write_json_atomic", fail)
    assert _invoke(monkeypatch, [_write_spec(skill, spec), "--skill", skill, "--out-dir", archive]) == 2
    assert "cannot publish manifest" in capsys.readouterr().err
    assert not archive.exists()


@pytest.mark.parametrize("conflict", ["exists", "inside", "parent"])
def test_snapshot_output_conflicts_fail_before_fetching(monkeypatch, capsys, case, conflict):
    skill, spec = case
    archive = skill.parent / "archive"
    args = [_write_spec(skill, spec), "--skill", skill, "--out-dir", archive]
    if conflict == "exists":
        archive.mkdir()
    elif conflict == "parent":
        args[-1] = archive / "snapshot"
        args.extend(["--out", archive])
    else:
        args.extend(["--out", archive / "audit.json"])
    assert _invoke(monkeypatch, args) == 2
    assert ("new directory" if conflict == "exists" else "separate paths") in capsys.readouterr().err


@pytest.mark.parametrize(("tag", "version", "files", "expected"), [
    ("cp39-cp39-manylinux_2_28_x86_64", "1.0", [], "contradicted"),
    ("cp39-cp39-manylinux_2_28_x86_64", "1.0", [("pkg-1.0-cp311-cp311-manylinux_2_28_x86_64.whl", False)], "contradicted"),
    ("cp311-cp311-manylinux_2_28_x86_64", "1.0", [("pkg-1.0-cp311-cp311-manylinux_2_28_x86_64.whl", False)], "supported"),
    ("py3-none-any", "1.0", [("pkg-1.0-py2.py3-none-any.whl", False)], "supported"),
    ("py3-none-any", "1.0", [("pkg-1.0-1build-py2.py3-none-any.whl", False)], "supported"),
    ("py3-none-any", "1.0", [("pkg-1.0-py3-none-any.whl", True)], "contradicted"),
    ("py3-none-any", "1.0", [("pkg-1.0-py3-none-any.whl", "false")], "unverified"),
    ("py3-none-any", "1.0", [("not-a-wheel.whl", False)], "unverified"),
    ("py3-none-any", "1.0", [("pkg--py3-none-any.whl", False)], "unverified"),
    ("py3-none-any", "1.0", [("other-9.0-py3-none-any.whl", False)], "unverified"),
    ("py3-none-any", "1.0", [("pkg-9.0-py3-none-any.whl", False)], "unverified"),
    ("py3-none-any", "1.0", [("pkg-1.0-build-py3-none-any.whl", False)], "unverified"),
    ("py3-none-any", "1.0", [("pkg-1.0-py3-none-any.whl", False), ("not-a-wheel.whl", True)], "unverified"),
    ("py3-none-any", "9.0", [], "unverified"),
    (None, "1.0", [], "unverified"),
])
def test_pypi_wheel_check_matches_release_and_target_tags(monkeypatch, capsys, case, tag, version, files, expected):
    skill, spec = case
    spec["targets"].pop("new")
    if tag is not None:
        spec["targets"]["old"]["wheel_tags"] = [tag]
    spec["claims"] = {
        "artifact": _claim("Use artifact number 1.", "unguarded", check={"source": "registry", "pypi_wheel": "PKG"}),
    }
    evidence = {"info": {"name": "pkg", "version": version},
                "urls": [{"filename": filename, "packagetype": "bdist_wheel", "yanked": yanked}
                         for filename, yanked in files]}
    (skill.parent / "old-registry.json").write_text(json.dumps(evidence), encoding="utf-8")
    assert _invoke(monkeypatch, [_write_spec(skill, spec), "--skill", skill, "--json"]) == {
        "supported": 0, "contradicted": 1, "unverified": 3,
    }[expected]
    target = json.loads(capsys.readouterr().out)["data"]["targets"]["old"]
    assert target["verdicts"]["artifact"]["status"] == expected
    if tag:
        assert target["wheel_tags"] == [tag]
    if expected == "supported":
        assert target["verdicts"]["artifact"]["observed"] == files[0][0]


@pytest.mark.parametrize("invalid", [{"packagetype": None}, {"packagetype": 42}, {"packagetype": ""}, None, {}])
@pytest.mark.parametrize("has_wheel", [False, True])
def test_invalid_pypi_package_type_leaves_wheel_evidence_unverified(invalid, has_wheel):
    files = [{"filename": "pkg-1.0-py3-none-any.whl", "packagetype": "bdist_wheel", "yanked": False}] if has_wheel else []
    evidence = {"info": {"name": "pkg", "version": "1.0"}, "urls": [*files, invalid]}

    result = check_pypi_wheel(json.dumps(evidence), "pkg", {"version": "1.0", "wheel_tags": ["py3-none-any"]})

    assert result["status"] == "unverified"


@pytest.mark.parametrize(("version", "expected"), [("v1.0.0", "supported"), ("unknown", "unverified")])
def test_pypi_wheel_normalizes_release_identity(version, expected):
    evidence = {
        "info": {"name": "Some.Pkg", "version": "1.0"},
        "urls": [{"filename": "some_pkg-1.0-py3-none-any.whl", "packagetype": "bdist_wheel", "yanked": False}],
    }

    result = check_pypi_wheel(json.dumps(evidence), "some-pkg", {"version": version, "wheel_tags": ["py3-none-any"]})

    assert result["status"] == expected


@pytest.mark.parametrize("invalid", [None, 42, ["pkg"]])
def test_invalid_pypi_project_name_leaves_wheel_evidence_unverified(invalid):
    evidence = {"info": {"name": invalid, "version": "1.0"}, "urls": []}

    result = check_pypi_wheel(json.dumps(evidence), "pkg", {"version": "1.0", "wheel_tags": ["py3-none-any"]})

    assert result["status"] == "unverified"


def test_capture_help_runs_an_explicit_cli_and_preserves_existing_file(monkeypatch, capsys, tmp_path):
    out = tmp_path / "new" / "help.txt"
    args = ["--out", out, "--", sys.executable, "-m", "json.tool", "--help"]
    assert _invoke(monkeypatch, args, command="capture-help") == 0
    text = out.read_text(encoding="utf-8")
    assert "--sort-keys" in text
    assert _invoke(monkeypatch, args, command="capture-help") == 2
    assert "new help file" in capsys.readouterr().err
    assert out.read_text(encoding="utf-8") == text


def test_capture_help_reports_its_file_in_json(monkeypatch, capsys, tmp_path):
    out = tmp_path / "help.txt"
    args = ["--out", out, "--json", "--", sys.executable, "--help"]
    assert _invoke(monkeypatch, args, command="capture-help") == 0
    report = json.loads(capsys.readouterr().out)
    assert schema_errors("cli_output.v1", report) == []
    assert report["kind"] == "skill capture-help"
    assert report["data"] == {"path": str(out), "exit_code": 0}
    assert "--version" in out.read_text(encoding="utf-8")


def test_capture_help_saves_listing_from_nonzero_exit(monkeypatch, capsys, tmp_path):
    out = tmp_path / "help.txt"
    result = process.Completed(("tool",), 2, stdout_bytes=b"usage: tool\n", stderr_bytes=b"  --example VALUE\n")
    monkeypatch.setattr(process, "run", lambda argv, **kw: result)

    args = ["--out", out, "--json", "--", "tool", "--help"]
    assert _invoke(monkeypatch, args, command="capture-help") == 0
    assert out.read_text(encoding="utf-8") == "usage: tool\n  --example VALUE\n"
    assert json.loads(capsys.readouterr().out)["data"]["exit_code"] == 2


@pytest.mark.parametrize(("result", "error"), [
    (process.Completed(("tool",), 0, stderr_bytes=b"  --example VALUE"), None),
    (process.Completed(("tool",), 3), "failed"),
    (process.Completed(("tool",), 2, stderr_bytes=b"unknown option --help"), "failed"),
    (process.Completed(("tool",), 0, truncated=True), "capture limit"),
    (process.Completed(("tool",), 0, timed_out=True), "deadline"),
    (process.Completed(("tool",), 0), "no text"),
])
def test_capture_help_only_saves_complete_success(monkeypatch, capsys, tmp_path, result, error):
    out = tmp_path / "help.txt"
    monkeypatch.setattr(process, "run", lambda argv, **kw: result)
    args = ["--out", out, "--", "tool", "-h"]
    if error:
        assert _invoke(monkeypatch, args, command="capture-help") == 2
        assert error in capsys.readouterr().err
        assert not out.exists()
    else:
        assert _invoke(monkeypatch, args, command="capture-help") == 0
        assert out.read_text(encoding="utf-8") == "  --example VALUE"
