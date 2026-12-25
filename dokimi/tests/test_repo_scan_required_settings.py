# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2223: ``guidance.scan_config`` names the settings file `repo scan` must have read; a scan that read another or none is incomplete.

Contract: repo-evaluation-contract.md §2, "`guidance.scan_config` names the settings file".
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from dokimi import cli
from dokimi.artifacts import SCHEMA_DIR, load_artifact
from dokimi.repos.l0.config import CONFIG_PATHS
from dokimi.repos.manifest import parse_manifest
from repo_eval_fixture import cli_parser

MANIFEST = ".github/dokimi/repo.yaml"
FIRST, SECOND = ".github/dokimi/scan.toml", ".dokimi/scan.toml"
STRICT = 'identifiers = "fail"\n'
AGENTS = "# AGENTS.md\n\n- Call `gone_helper` before a release.\n"
KEY = "guidance/scan_config"


def _manifest(key: str | None) -> str:
    """The issue's manifest, with ``key`` as the YAML of ``guidance.scan_config``."""
    text = "schema: repo_manifest.v1\nid: toy\nsource: {url: https://example.invalid/toy}\nguidance:\n  instructions: all\n"
    return text if key is None else f"{text}  scan_config: {key}\n"


def _tree(root: Path, key: str | None, files: dict[str, str]) -> Path:
    for rel, text in {MANIFEST: _manifest(key), "AGENTS.md": AGENTS, **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _run(root: Path, *flags: str) -> int:
    args = cli_parser().parse_args(["repo", "scan", str(root), "--fail-on", "fail", *flags])
    try:
        args.func(args)
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def _scan(capsys, root: Path, *flags: str) -> tuple[int, dict[str, Any]]:
    """The exit code and the JSON document of ``repo scan --fail-on fail`` with the manifest of the tree."""
    code = _run(root, "--json", *(flags or ("--manifest", MANIFEST)))
    return code, json.loads(capsys.readouterr().out)


def _reason(expected: str, read: str) -> str:
    return f"{KEY} is not the settings file read: the manifest expects {expected}, the scan read {read}"


@pytest.mark.parametrize("files", [{}, {FIRST: ""}, {SECOND: ""}], ids=["no-file", "first", "second"])
def test_a_manifest_without_the_key_is_complete_whatever_file_the_scan_read(tmp_path, capsys, files):
    code, doc = _scan(capsys, _tree(tmp_path, None, files))
    assert (code, doc["data"]["incomplete"], doc["data"]["incomplete_reasons"], doc["data"]["warnings"]) == (0, False, [], [])


def test_a_deleted_settings_file_is_incomplete_with_the_key(tmp_path, capsys):
    code, doc = _scan(capsys, _tree(tmp_path, FIRST, {}))
    reason = _reason(FIRST, "none (defaults)")
    assert (code, doc["data"]["incomplete"], doc["data"]["incomplete_reasons"], doc["data"]["warnings"]) == (1, True, [reason], [reason])


@pytest.mark.parametrize(("expected", "present"), [(FIRST, SECOND), (SECOND, FIRST)])
def test_a_file_at_the_other_read_path_is_not_the_one_the_manifest_names(tmp_path, capsys, expected, present):
    code, doc = _scan(capsys, _tree(tmp_path, expected, {present: ""}))
    data, reason = doc["data"], _reason(expected, present)
    assert data["scan_config"]["source"] == present  # the key does not change which file is read
    assert (code, data["incomplete"], data["incomplete_reasons"], data["warnings"]) == (1, True, [reason], [reason])


def test_with_both_files_the_first_is_read_so_only_a_key_that_names_it_is_met(tmp_path, capsys):
    both = f"{FIRST} and {SECOND} both exist: {FIRST} is read, the settings in {SECOND} are not applied"
    files = {FIRST: "", SECOND: STRICT}
    code, doc = _scan(capsys, _tree(tmp_path / "second", SECOND, files))
    reason = _reason(SECOND, FIRST)
    assert (code, doc["data"]["incomplete_reasons"], doc["data"]["warnings"]) == (1, [reason], [reason, both])
    code, doc = _scan(capsys, _tree(tmp_path / "first", FIRST, files))
    assert (code, doc["data"]["incomplete"], doc["data"]["incomplete_reasons"], doc["data"]["warnings"]) == (0, False, [], [both])


def test_a_file_the_scan_never_reads_leaves_its_warning_beside_the_reason(tmp_path, capsys):
    code, doc = _scan(capsys, _tree(tmp_path, FIRST, {".github/scan.toml": STRICT}))
    reason = _reason(FIRST, "none (defaults)")
    stray = f".github/scan.toml is not read: the scan reads {FIRST} or {SECOND}"
    assert (code, doc["data"]["incomplete_reasons"], doc["data"]["warnings"]) == (1, [reason], [reason, stray])


def test_a_named_file_with_an_error_keeps_its_one_reason(tmp_path, capsys):
    code, doc = _scan(capsys, _tree(tmp_path, FIRST, {FIRST: "colour = 1\n"}))
    error = f"{FIRST}: unknown key(s) colour"
    assert (code, doc["data"]["incomplete_reasons"], doc["data"]["warnings"]) == (1, [error], [error])


def test_an_error_of_the_other_file_comes_before_the_reason_in_both_lists(tmp_path, capsys):
    """repo_readiness.v1: ``incomplete_reasons`` are the warnings "as they appear in `warnings` and in its order"."""
    code, doc = _scan(capsys, _tree(tmp_path, FIRST, {SECOND: "colour = 1\n"}))
    both = [f"{SECOND}: unknown key(s) colour", _reason(FIRST, SECOND)]
    assert (code, doc["data"]["incomplete_reasons"], doc["data"]["warnings"]) == (1, both, both)


@pytest.mark.parametrize(("settings", "code", "failed"), [("", 0, 0), (STRICT, 1, 1)], ids=["passes", "claim-fails"])
def test_a_named_file_that_is_read_leaves_the_exit_to_the_claims(tmp_path, capsys, settings, code, failed):
    got, doc = _scan(capsys, _tree(tmp_path, FIRST, {FIRST: settings}))
    data = doc["data"]
    assert (got, data["counts"]["fail"]) == (code, failed)
    assert (data["incomplete"], data["incomplete_reasons"], data["warnings"]) == (False, [], [])


@pytest.mark.parametrize("key", [".github/scan.toml", "required", '""', "null", f"[{FIRST}]"],
                         ids=["another-path", "required", "empty", "null", "list"])
def test_a_key_that_is_no_read_path_is_a_manifest_error(tmp_path, monkeypatch, capsys, key):
    root = _tree(tmp_path, key, {FIRST: ""})
    monkeypatch.setattr("sys.argv", ["dokimi", "repo", "scan", str(root), "--manifest", MANIFEST])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    assert f"{MANIFEST}: invalid repo_manifest.v1:\n  - {KEY}: " in capsys.readouterr().err


def test_a_head_that_deletes_the_file_fails_with_a_baseline_too(tmp_path, capsys):
    root, base = _tree(tmp_path / "tree", FIRST, {FIRST: STRICT}), tmp_path / "base.json"
    assert _run(root, "--manifest", MANIFEST, "--out", str(base)) == 1
    (root / FIRST).unlink()
    capsys.readouterr()
    code, doc = _scan(capsys, root, "--manifest", MANIFEST, "--baseline", str(base))
    data, reason = doc["data"], _reason(FIRST, "none (defaults)")
    assert (code, data["incomplete"], data["incomplete_reasons"]) == (1, True, [reason])
    assert reason in data["warnings"]  # beside the weaker-settings warning of #2108


def _located(doc: dict[str, Any]) -> list[tuple[str, str | None]]:
    return [(f["level"], f["file"]) for s in doc["subjects"] for f in s["findings"] if f["message"].startswith(KEY)]


def test_the_finding_is_at_the_manifest_and_unlocated_for_one_outside_the_tree(tmp_path, capsys):
    root = _tree(tmp_path / "tree", FIRST, {SECOND: ""})
    assert _located(_scan(capsys, root)[1]) == [("warn", MANIFEST)]
    outside = tmp_path / "outside.yaml"
    outside.write_text(_manifest(FIRST), encoding="utf-8")
    assert _located(_scan(capsys, root, "--manifest-file", str(outside))[1]) == [("warn", None)]


def test_the_text_output_and_the_gate_message_give_the_reason(tmp_path, capsys):
    assert _run(_tree(tmp_path, FIRST, {}), "--manifest", MANIFEST) == 1
    out, err = capsys.readouterr()
    reason = _reason(FIRST, "none (defaults)")
    assert f"  incomplete: {reason} (repo scan --fail-on fail exits 1)" in out.splitlines()
    assert f"✗ scan incomplete: {reason}" in err.splitlines()


@pytest.mark.parametrize("key", [None, FIRST, SECOND])
def test_the_manifest_written_back_has_the_key_only_when_it_was_set(key):
    guidance = {"globs": ["**/AGENTS.md"], "also_scan": [], **({} if key is None else {"scan_config": key})}
    manifest = parse_manifest({"schema": "repo_manifest.v1", "id": "toy", "guidance": guidance})
    assert manifest.to_dict()["guidance"] == guidance


def test_the_schema_lists_the_paths_the_scan_reads():
    schema = json.loads((SCHEMA_DIR / "repo_manifest.v1.json").read_text(encoding="utf-8"))
    assert schema["properties"]["guidance"]["properties"]["scan_config"]["enum"] == list(CONFIG_PATHS)


def test_the_plan_of_a_run_directory_pins_the_key(tmp_path, monkeypatch, capsys):
    """docs/run-directories.md, `repo scan`: one tree fails under a ``--manifest-file`` with the key and passes under
    one without, so the two are two plans; the manifest lies outside the tree, whose digest does not pin it."""
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    monkeypatch.delenv("DOKIMI_RUN_ID", raising=False)
    monkeypatch.chdir(tmp_path)
    root, outside, plans = _tree(tmp_path / "tree", None, {}), tmp_path / "outside.yaml", {}
    for name, key in {"without": None, "first": FIRST, "second": SECOND}.items():
        outside.write_text(_manifest(key), encoding="utf-8")
        assert _run(root, "--manifest-file", str(outside), "--out-dir", name) == (0 if key is None else 1)
        plans[name] = load_artifact("plan", tmp_path / name / "plan.v1.json")
    assert len({p["grader"]["digest"] for p in plans.values()}) == 3
