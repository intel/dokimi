# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`runs show` (#278): one artifact's fields, schema check, contents and neighbours; a failed
schema check exits 0, an address that is not an artifact under the root exits 2."""

from __future__ import annotations

import dataclasses
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from dokimi import cli
from dokimi.artifacts import SCHEMA_DIR, SCHEMA_VERSIONS, run_id, save_artifact
from dokimi.runs import kinds
from dokimi.runs.show import MAX_SIBLINGS, Shown, show

#: What ``contents`` counts in each kind's fixture (the length of its top-level lists).
CONTENTS = {
    "answers.v1": {"answers": 1},
    "arms.v1": {"arms": 4, "answers": 0},
    "eval.v1": {"evaluations": 1},
    "eval_controls.v1": {"tasks": 1},
    "answer_key.v1": {"questions": 10, "tasks": 2},
    "choice_scan.v1": {"answers": 1},
    "context_trace_summary.v1": {"traces": 2},
    "release_check_spec.v1": {"retirements": 0, "listings": 1, "pages": 1},
    "release_check.v1": {"items": 6},
    "install_eval.v1": {"coverage": 5, "findings": 0},
    "ai_ready_scorecard.v1": {"actions": 12, "fixes": 12},
    "findings.v1": {"findings": 1},
    "explore_runs.v1": {"tasks": 1, "arms": 2, "results": 2},
    "guidance_reach.v1": {"files": 5, "scenarios": 5, "records": 25},
    "skill_discovery.v1": {"cases": 4, "scenarios": 1, "records": 4},
    "matrix_rollup.v1": {"cells": 2},
    "novelty_retest.v1": {"items": 1, "warnings": 0},
    "routing.v1": {},
    "skill_sensitivity.v1": {},
    "novelty.v1": {"conflicts": 0, "warnings": 2},
    "novelty_atoms.v1": {"atoms": 2, "conflicts": 1},
    "plan.v1": {"cells": 6},
    "plugin_delta.v1": {"arms": 2},
    "questions.v2": {"questions": 3},
    "repo_budget.v1": {"entries": 9},
    "run_context.v1": {},
    "effective_instructions.v1": {"receipts": 1},
    "reach_matrix.v1": {"runs": 2, "cells": 3},
    "repo_environment.v1": {"instructions": 4, "findings": 13},
    "repo_hits_judged.v1": {"pairs": 3},
    "repo_readiness.v1": {"files": 2, "claims": 52},
    "result.v1": {"cells": 6},
    "run.v1": {"artifacts": 2},
    "security_report.v1": {"arms": 2, "cells": 4},
    "subject_scorecard.v2": {"cells": 0},
    "skill_evidence.v1": {"results": 2, "warnings": 0},
    "skill_drift.v1": {},
    "skill_drift_spec.v1": {},
    "cli_routes.v1": {"roots": 2, "leaves": 2, "tombstones": 1},
    "report_summary.v1": {"checks": 1, "subjects": 1},
    "repo_ledger.v1": {"rules": 2},
    "headroom.v1": {"items": 2, "inputs": 1},
    "arms_reps.v1": {"arms": 2, "inputs": 2},
    "redteam.v1": {"violations": 2, "questions": 2},
    "skill_coverage.v1": {"requirements": 3, "candidate_checks": 1},
    "leak.v1": {"violations": 1, "items": 2},
    "eval_coverage.v2": {"gaps": 1, "evals": 2, "orphans": 1},
    "eval_drafts.v1": {"evals": 1, "targets": 2},
    "coverage_map.v1": {"entries": 2},
    "catalog_eval.v1": {"skills": 1, "problems": 0},
    "catalog_similar.v1": {"duplicate_groups": 1, "clusters": 1, "edges": 1},
    "need_graph.v1": {"nodes": 3, "edges": 1},
    "task_inspect.v1": {"items": 4},
    "delivery.v1": {"required": 2, "observations": 2},
    "task_journal.v1": {"data.tasks": 1, "data.harnesses": 2},
    "task_runs.v1": {"tasks": 6, "harnesses": 2, "results": 24},
    "agent_run.v1": {"sessions": 1, "usage": 1},
    "visibility_scenarios.v1": {"aliases": 1, "evidence": 1, "edges": 0, "scenarios": 1},
    "visibility_discovery.v1": {"aliases": 1, "results": 1},
    "visibility_intents.v1": {"intents": 1},
    "visibility_query_families.v1": {"families": 1},
    "visibility_review.v1": {"results": 1},
    "visibility_journey.v1": {},
    "tool_study.v1": {"rows": 2},
    "routing_study.v1": {"rows": 2, "catalog": 2},
    "tool_interface.v1": {"operations": 3},
    "visibility_questions.v1": {"questions": 1, "evidence": 1},
    "visibility_decision.v1": {},
    "visibility_score.v1": {},
    "visibility_question_review.v1": {"decisions": 1, "results": 1},
    "visibility_review_checkpoint.v1": {"attempts": 1},
    "visibility_split_manifest.v1": {},
    "tool_preference.v1": {"items": 16, "results": 16},
    "ragas.v1": {},
    "grounding.v1": {"per_question": 1},
    "checklist.v1": {"questions": 1},
    "judge_wording.v1": {},
    "cross_judge.v1": {"unscored": 0},
    "judge_validity.v1": {},
    "pairwise.v1": {"errors": 0},
    "personas.v1": {"personas": 2},
    "persona_analysis.v1": {"use_cases": 1, "api_patterns": 2, "topics": 1},
    "question_panel.v1": {"questions": 2},
    "question_quality.v1": {"questions": 2, "trivial_questions": 1, "recommendations": 1},
    "report_qa.v1": {"records": 1},
    "docling_sources.v1": {"files": 2},
    "docs_run.v1": {"docs": 2},
    "dashboard.v1": {"products": 1},
    "baseline_manifest.v1": {"baselines": 2},
    "memory_event.v1": {"scope": 1, "fallback_reasons": 0},
    "memory_snapshot.v1": {},
    "memory_dream.v1": {"operations": 0},
    "memory_probe.v1": {"trials": 1},
    "opportunities.v1": {"inputs": 1, "items": 1},
}

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "artifacts"


def _fixture(version: str) -> dict:
    return json.loads((FIXTURES / f"{version}.json").read_text(encoding="utf-8"))


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    root = tmp_path / "results"
    save_artifact("arms", {**_fixture("arms.v1"), "generated_at": "2026-10-29T14:02:00Z"},
                  root / "arms" / "onetbb.json")
    save_artifact("plugin_delta", _fixture("plugin_delta.v1"), root / "arms" / "plugin_delta.json")
    (root / "arms" / "onetbb.md").write_text("# arms", encoding="utf-8")
    (root / "arms" / "onetbb-matrix").mkdir()
    return root


def _show(monkeypatch, capsys, *argv: str):
    monkeypatch.setattr("sys.argv", ["dokimi", "runs", "show", *argv])
    cli.main()
    return capsys.readouterr()


def _fails(monkeypatch, capsys, *argv: str) -> str:
    with pytest.raises(SystemExit) as exc:
        _show(monkeypatch, capsys, *argv)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith("Error: ") and "Traceback" not in err
    return err


@pytest.mark.parametrize("kind", sorted(kinds.FIELDS))
def test_every_count_is_a_top_level_list_of_the_kinds_schema(kind):
    schema = json.loads((SCHEMA_DIR / f"{SCHEMA_VERSIONS[kind]}.json").read_text("utf-8"))
    for key in kinds.FIELDS[kind].counts:
        if kind == "task_journal":
            # Each receipt type declares its own data object in one of the schema's alternatives.
            parent, field = key.split(".")
            assert any(case["properties"][parent]["properties"].get(field, {}).get("type") == "object"
                       for case in schema["oneOf"]), key
            continue
        declared = schema["properties"][key].get("type")
        assert declared == "array" or "array" in (declared or []), (kind, key)


def test_a_valid_artifact_shows_its_fields_contents_and_neighbours(monkeypatch, capsys, root):
    out = _show(monkeypatch, capsys, "arms/onetbb.json").out

    size = (root / "arms" / "onetbb.json").stat().st_size
    assert out.splitlines() == [
        "path:       arms/onetbb.json",
        "kind:       arms (arms.v1)",
        "schema:     valid",
        "subject:    onetbb",
        "model:      m",
        "time:       2026-10-29T14:02:00Z",
        f"run_id:     {run_id()}",
        f"size:       {size:,} bytes",
        "contents:   arms: 4, answers: 0",
        "next to it: onetbb-matrix/, onetbb.md, plugin_delta.json (plugin_delta.v1)",
    ]


def test_the_path_may_be_absolute_or_from_the_working_directory(monkeypatch, capsys, root):
    first = _show(monkeypatch, capsys, "arms/onetbb.json").out
    assert _show(monkeypatch, capsys, str(root / "arms" / "onetbb.json")).out == first
    assert _show(monkeypatch, capsys, "results/arms/onetbb.json").out == first


def test_an_artifact_that_fails_its_schema_lists_the_errors_and_exits_0(monkeypatch, capsys, root):
    data = json.loads((root / "arms" / "onetbb.json").read_text(encoding="utf-8"))
    data["arms"], data["total_questions"] = "baseline", "six"
    (root / "arms" / "bad.json").write_text(json.dumps(data, indent=2), encoding="utf-8")

    lines = _show(monkeypatch, capsys, "arms/bad.json").out.splitlines()  # no SystemExit: 0

    assert lines[2:5] == [
        "schema:     invalid, 2 errors",
        "  - arms: 'baseline' is not of type 'array'",
        "  - total_questions: 'six' is not of type 'integer'",
    ]
    assert lines[5] == "subject:    onetbb"


def test_a_finished_novelty_record_without_its_summaries_is_invalid_but_a_partial_one_is_not(
        monkeypatch, capsys, root):
    data = {"schema_version": "novelty.v1", **_fixture("novelty.v1")}  # the version leads the file
    for name in ("paired", "k0", "spans"):
        del data[name]
    (root / "novelty.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    partial = {**data, "status": "partial",
               "partial": {"reason": "spend_cap", "stage": "measurement", "message": "stopped"}}
    (root / "novelty.partial.json").write_text(json.dumps(partial, indent=2), encoding="utf-8")

    finished = _show(monkeypatch, capsys, "novelty.json").out
    assert "schema:     invalid, 3 errors" in finished
    assert "  - <root>: 'paired' is a required property" in finished
    assert "schema:     valid" in _show(monkeypatch, capsys, "novelty.partial.json").out


def test_a_time_the_artifact_does_not_record_is_shown_as_the_files_mtime(monkeypatch, capsys, root):
    stamp = 1_780_000_000
    os.utime(root / "arms" / "plugin_delta.json", (stamp, stamp))
    out = _show(monkeypatch, capsys, "arms/plugin_delta.json").out

    (time_line,) = [line for line in out.splitlines() if line.startswith("time:")]
    when = datetime.fromtimestamp(stamp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
    assert time_line == f"time:       - ({when} UTC, the file's mtime)"


@pytest.mark.parametrize("address, message", [
    ("arms/nope.json", "no file arms/nope.json under the runs root results/"),
    ("arms", "arms is a directory; runs show takes one artifact file"),
    ("arms/onetbb.md", "arms/onetbb.md is not an artifact: it does not open with a schema_version"),
    ("../outside.json", "../outside.json is not under the runs root results/"),
    ("pairwise.json", "pairwise.json is not an artifact of a registered kind: "
                      "schema_version pairwise.v0"),
    ("broken.json", "broken.json: not valid JSON: Expecting value at line 1"),
])
def test_an_address_that_is_not_an_artifact_under_the_root_exits_2(monkeypatch, capsys, root,
                                                                   address, message):
    (root.parent / "outside.json").write_text(json.dumps({"schema_version": "eval.v1"}),
                                              encoding="utf-8")
    (root / "pairwise.json").write_text(json.dumps({"schema_version": "pairwise.v0"}),
                                        encoding="utf-8")
    (root / "broken.json").write_text('{"schema_version": "eval.v1", "x": [', encoding="utf-8")

    assert _fails(monkeypatch, capsys, address) == f"Error: {message}\n"


def test_an_absolute_path_outside_the_root_exits_2(monkeypatch, capsys, root, tmp_path):
    other = tmp_path / "eval.json"
    save_artifact("eval", _fixture("eval.v1"), other)

    assert "is not under the runs root" in _fails(monkeypatch, capsys, str(other))


def test_show_without_a_root_exits_2(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)

    err = _fails(monkeypatch, capsys, "x.json")

    assert err.startswith("Error: no runs root: results/ does not exist")


def test_json_has_the_list_fields_the_schema_check_and_the_neighbours(monkeypatch, capsys, root):
    doc = json.loads(_show(monkeypatch, capsys, "arms/onetbb.json", "--json").out)
    data = doc["data"]

    assert doc["summary"]["schema_valid"] is True
    assert data == {
        "schema_version": "arms.v1", "kind": "arms", "run_id": run_id(), "subject": "onetbb",
        "model": "m", "generated_at": "2026-10-29T14:02:00Z", "path": "arms/onetbb.json",
        "size_bytes": (root / "arms" / "onetbb.json").stat().st_size, "root": "results",
        "schema": "arms.v1", "schema_valid": True, "schema_errors": [],
        "contents": {"arms": 4, "answers": 0},
        "siblings": [{"name": "onetbb-matrix/", "schema_version": None},
                     {"name": "onetbb.md", "schema_version": None},
                     {"name": "plugin_delta.json", "schema_version": "plugin_delta.v1"}],
        "siblings_total": 3, "siblings_error": None,
    }


def test_json_of_an_invalid_artifact_carries_its_errors(monkeypatch, capsys, root):
    (root / "arms" / "bad.json").write_text(json.dumps({"schema_version": "arms.v1"}),
                                            encoding="utf-8")

    doc = json.loads(_show(monkeypatch, capsys, "arms/bad.json", "--json").out)
    data = doc["data"]

    assert doc["summary"]["schema_valid"] is False
    assert data["schema_valid"] is False
    assert sorted(data["schema_errors"]) == ["<root>: 'answers' is a required property",
                                             "<root>: 'arms' is a required property"]


def test_a_crowded_directory_names_the_first_neighbours_and_counts_the_rest(monkeypatch, capsys,
                                                                            root):
    for i in range(MAX_SIBLINGS + 5):
        (root / "arms" / f"z{i:02}.log").write_text("", encoding="utf-8")

    data = json.loads(_show(monkeypatch, capsys, "arms/onetbb.json", "--json").out)["data"]
    text = _show(monkeypatch, capsys, "arms/onetbb.json").out

    assert len(data["siblings"]) == MAX_SIBLINGS and data["siblings_total"] == MAX_SIBLINGS + 8
    assert text.rstrip().endswith(", and 8 more")


def test_a_superseded_version_is_checked_against_its_own_schema(monkeypatch, capsys, root):
    old = {"schema_version": "questions.v1",
           **{k: v for k, v in _fixture("questions.v1").items() if k != "schema_version"}}
    (root / "q.json").write_text(json.dumps(old, indent=2), encoding="utf-8")

    data = json.loads(_show(monkeypatch, capsys, "q.json", "--json").out)["data"]

    assert (data["schema"], data["schema_valid"], data["kind"]) == ("questions.v1", True,
                                                                    "questions")


def test_the_count_is_kept_for_every_list_of_every_kind(tmp_path):
    assert set(CONTENTS) == set(SCHEMA_VERSIONS.values())
    for version, expected in CONTENTS.items():
        save_artifact(kinds.VERSION_KINDS[version], _fixture(version), tmp_path / f"{version}.json")
        assert show(tmp_path, f"{version}.json").contents == expected, version


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs are POSIX")
def test_a_fifo_is_named_as_a_neighbour_and_refused_as_an_address(monkeypatch, capsys, root):
    os.mkfifo(root / "arms" / "pipe.json")  # opening it would block

    data = json.loads(_show(monkeypatch, capsys, "arms/onetbb.json", "--json").out)["data"]
    assert {"name": "pipe.json", "schema_version": None} in data["siblings"]
    assert _fails(monkeypatch, capsys, "arms/pipe.json") == "Error: arms/pipe.json is not a regular file\n"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_neighbour_that_cannot_be_stated_is_named_not_a_crash(monkeypatch, capsys, root):
    (root / "arms" / "loop").symlink_to(root / "arms" / "loop")

    data = json.loads(_show(monkeypatch, capsys, "arms/onetbb.json", "--json").out)["data"]

    assert {"name": "loop", "schema_version": None} in data["siblings"]


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0,
                    reason="POSIX permissions; root lists every directory")
def test_a_directory_that_cannot_be_listed_still_shows_its_artifact(monkeypatch, capsys, root):
    (root / "arms").chmod(0o311)  # files can be opened by name, the directory cannot be listed
    try:
        data = json.loads(_show(monkeypatch, capsys, "arms/onetbb.json", "--json").out)["data"]
        text = _show(monkeypatch, capsys, "arms/onetbb.json").out
    finally:
        (root / "arms").chmod(0o755)

    assert (data["siblings"], data["siblings_error"]) == ([], "cannot list: Permission denied")
    assert text.splitlines()[-1] == "next to it: cannot list: Permission denied"


def test_control_characters_in_fields_are_escaped(monkeypatch, capsys, root):
    save_artifact("arms", {**_fixture("arms.v1"), "library_name": "evil\x1b[2J\nnext"},
                  root / "evil.json")

    lines = _show(monkeypatch, capsys, "evil.json").out.splitlines()

    assert "subject:    evil\\x1b[2J\\nnext" in lines and len(lines) == 10


def test_an_unknown_version_is_named_escaped_in_the_error(monkeypatch, capsys, root):
    (root / "x.json").write_text(json.dumps({"schema_version": "v\u2028forged"}, ensure_ascii=False),
                                 encoding="utf-8")

    err = _fails(monkeypatch, capsys, "x.json")

    assert err == ("Error: x.json is not an artifact of a registered kind: "
                   "schema_version v\\u2028forged\n")


def test_an_mtime_past_the_year_9999_is_shown_as_seconds(monkeypatch, capsys, root):
    from dokimi.commands import runs as runs_cmd

    real = show(root, "arms/plugin_delta.json")
    far = Shown(artifact=dataclasses.replace(real.artifact, mtime=253402300800.0),
                schema=real.schema, errors=[], contents=real.contents)
    monkeypatch.setattr(runs_cmd, "show_target", lambda root, address: far)

    out = _show(monkeypatch, capsys, "arms/plugin_delta.json").out

    assert "time:       - (@253402300800 UTC, the file's mtime)" in out.splitlines()


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0,
                    reason="POSIX permissions; root searches every directory")
def test_an_address_in_a_directory_that_cannot_be_searched_exits_2(monkeypatch, capsys, root):
    (root / "arms").chmod(0o600)
    try:
        err = _fails(monkeypatch, capsys, "arms/onetbb.json")
    finally:
        (root / "arms").chmod(0o755)

    assert err == "Error: arms/onetbb.json: cannot read: Permission denied\n"  # 3.14 too


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
@pytest.mark.parametrize("address", ["linked/eval.json", "external.json"])
def test_a_symlink_that_leads_outside_the_root_is_not_read(monkeypatch, capsys, root, address):
    save_artifact("eval", _fixture("eval.v1"), root.parent / "ext" / "eval.json")
    (root / "linked").symlink_to(root.parent / "ext", target_is_directory=True)
    (root / "external.json").symlink_to(root.parent / "ext" / "eval.json")

    err = _fails(monkeypatch, capsys, address)

    assert err == f"Error: {address} leads outside the runs root results/\n"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_symlink_inside_the_root_is_shown_by_its_own_name(monkeypatch, capsys, root):
    (root / "latest.json").symlink_to(root / "arms" / "onetbb.json")

    data = json.loads(_show(monkeypatch, capsys, "latest.json", "--json").out)["data"]

    assert (data["path"], data["kind"]) == ("latest.json", "arms")


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_the_real_path_of_a_symlinked_root_is_inside_it(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    save_artifact("eval", _fixture("eval.v1"), tmp_path / "store" / "e.json")
    (tmp_path / "results").symlink_to(tmp_path / "store", target_is_directory=True)

    data = json.loads(_show(monkeypatch, capsys, str(tmp_path / "store" / "e.json"), "--json").out)["data"]

    assert data["path"] == "e.json"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_neighbour_that_links_outside_the_root_is_named_not_read(monkeypatch, capsys, root):
    save_artifact("eval", _fixture("eval.v1"), root.parent / "ext" / "eval.json")
    (root / "arms" / "ext.json").symlink_to(root.parent / "ext" / "eval.json")
    (root / "arms" / "in.json").symlink_to(root / "arms" / "plugin_delta.json")

    data = json.loads(_show(monkeypatch, capsys, "arms/onetbb.json", "--json").out)["data"]

    assert {"name": "ext.json", "schema_version": None} in data["siblings"]
    assert {"name": "in.json", "schema_version": "plugin_delta.v1"} in data["siblings"]


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0,
                    reason="POSIX permissions; root reads every file")
def test_an_artifact_that_cannot_be_opened_exits_2(monkeypatch, capsys, root):
    (root / "arms" / "onetbb.json").chmod(0o000)
    try:
        err = _fails(monkeypatch, capsys, "arms/onetbb.json")
    finally:
        (root / "arms" / "onetbb.json").chmod(0o644)

    assert err == "Error: arms/onetbb.json: cannot read: Permission denied\n"


@pytest.mark.skipif(os.name == "nt", reason="Windows paths cannot hold control characters")
def test_a_rejected_address_is_named_escaped(monkeypatch, capsys, root):
    err = _fails(monkeypatch, capsys, "missing\nforged\x1b[2J.json")

    assert err == "Error: no file missing\\nforged\\x1b[2J.json under the runs root results/\n"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_dot_dot_after_a_symlink_is_the_file_the_filesystem_opens(monkeypatch, capsys, root):
    save_artifact("eval", _fixture("eval.v1"), root / "nested" / "eval.json")
    save_artifact("plugin_delta", _fixture("plugin_delta.v1"), root / "eval.json")
    (root / "nested" / "deep").mkdir()
    (root / "link").symlink_to(root / "nested" / "deep", target_is_directory=True)

    data = json.loads(_show(monkeypatch, capsys, "link/../eval.json", "--json").out)["data"]

    assert (data["kind"], data["path"]) == ("eval", "nested/eval.json")


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_neighbours_are_never_listed_from_outside_the_root(monkeypatch, capsys, root):
    save_artifact("eval", _fixture("eval.v1"), root.parent / "ext" / "secret.json")
    (root / "linked").symlink_to(root.parent / "ext", target_is_directory=True)
    (root.parent / "ext" / "return.json").symlink_to(root / "arms" / "onetbb.json")

    data = json.loads(_show(monkeypatch, capsys, "linked/return.json", "--json").out)["data"]

    assert data["kind"] == "arms"
    assert [s["name"] for s in data["siblings"]] == ["onetbb-matrix/", "onetbb.md",
                                                     "plugin_delta.json"]


def test_an_absolute_address_under_a_root_named_with_dot_dot(tmp_path, monkeypatch, capsys):
    save_artifact("eval", _fixture("eval.v1"), tmp_path / "results" / "e.json")
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    monkeypatch.setenv("DOKIMI_RUNS_DIR", os.path.join("..", "results"))

    by_path = json.loads(_show(monkeypatch, capsys, str(tmp_path / "results" / "e.json"),
                               "--json").out)["data"]
    by_name = json.loads(_show(monkeypatch, capsys, "e.json", "--json").out)["data"]

    assert (by_path["path"], by_path["kind"]) == (by_name["path"], by_name["kind"]) == ("e.json",
                                                                                       "eval")


@pytest.fixture
def runs(root, monkeypatch):
    """Run ``nightly-1``: the arms run (saved again) and an eval; run ``nightly-2``: one eval.
    ``plugin_delta`` stays in this process's run."""
    for run, path in (("nightly-1", "e1.json"), ("nightly-2", "e2.json")):
        monkeypatch.setenv("DOKIMI_RUN_ID", run)
        save_artifact("eval", {**_fixture("eval.v1"), "evaluated_at": "2026-10-30T08:00:00Z"},
                      root / path)
    monkeypatch.setenv("DOKIMI_RUN_ID", "nightly-1")
    save_artifact("arms", {**_fixture("arms.v1"), "generated_at": "2026-10-31T09:00:00Z"},
                  root / "arms" / "onetbb.json")
    monkeypatch.delenv("DOKIMI_RUN_ID")
    return root


def test_a_run_id_shows_the_artifacts_of_that_run(monkeypatch, capsys, runs):
    lines = _show(monkeypatch, capsys, "nightly-1").out.splitlines()

    assert lines[:3] == ["run_id:     nightly-1", "artifacts:  2 (arms: 1, eval: 1)", ""]
    assert lines[3].split() == ["SCHEMA", "SUBJECT", "MODEL", "TIME", "(UTC)", "PATH"]
    assert [row.split()[-1] for row in lines[4:]] == ["arms/onetbb.json", "e1.json"]


def test_a_run_with_an_untimed_artifact_explains_the_star(monkeypatch, capsys, runs):
    """``plugin_delta`` records no time and stays in this process's run."""
    lines = _show(monkeypatch, capsys, run_id()).out.splitlines()

    assert lines[-2].split()[4].endswith("*") and lines[-2].endswith("arms/plugin_delta.json")
    assert lines[-1] == "* the file's mtime: the artifact records no time"


def test_json_of_a_run_has_its_artifacts_as_runs_list_rows(monkeypatch, capsys, runs):
    doc = json.loads(_show(monkeypatch, capsys, "nightly-2", "--json").out)
    data = doc["data"]

    assert doc["kind"] == "runs show" and doc["status"] == "complete"
    assert (data["root"], data["run_id"], data["unreadable"]) == ("results", "nightly-2", [])
    (row,) = data["artifacts"]
    assert (row["path"], row["kind"], row["run_id"]) == ("e2.json", "eval", "nightly-2")


def test_json_of_a_run_lists_every_artifact_newest_first(monkeypatch, capsys, runs):
    data = json.loads(_show(monkeypatch, capsys, "nightly-1", "--json").out)["data"]

    assert [row["path"] for row in data["artifacts"]] == ["arms/onetbb.json", "e1.json"]


def test_a_run_id_is_matched_whole_not_as_a_prefix_of_another(monkeypatch, capsys, runs):
    for run, path in (("r1", "r1.json"), ("r10", "r10.json")):
        monkeypatch.setenv("DOKIMI_RUN_ID", run)
        save_artifact("eval", _fixture("eval.v1"), runs / path)

    data = json.loads(_show(monkeypatch, capsys, "r1", "--json").out)["data"]

    assert [row["path"] for row in data["artifacts"]] == ["r1.json"]


def test_a_run_id_wins_over_a_directory_or_a_path_outside_the_root(monkeypatch, capsys, runs):
    """``DOKIMI_RUN_ID=nightly-1`` writing into ``results/nightly-1/`` is the natural layout."""
    (runs / "nightly-1").mkdir()
    (runs.parent / "nightly-2").write_text("{}", encoding="utf-8")  # in the working directory

    assert _show(monkeypatch, capsys, "nightly-1").out.startswith("run_id:     nightly-1\n")
    assert _show(monkeypatch, capsys, "nightly-2").out.startswith("run_id:     nightly-2\n")


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_directory_under_the_root_shadows_a_file_of_that_name_from_the_working_directory(
        monkeypatch, capsys, runs):
    """``runs show`` opens ``results/nightly-1`` first, as for any path, so the run is shown, and
    with no such run the directory's error stands: the in-root file never decides alone."""
    (runs / "nightly-1").mkdir()
    (runs.parent / "nightly-1").symlink_to(runs / "e1.json")
    (runs / "nightly-3").mkdir()
    (runs.parent / "nightly-3").symlink_to(runs / "e2.json")

    assert _show(monkeypatch, capsys, "nightly-1").out.startswith("run_id:     nightly-1\n")
    assert _fails(monkeypatch, capsys, "nightly-3") == (
        "Error: nightly-3 is a directory; runs show takes one artifact file\n")


def test_an_artifact_file_of_the_run_ids_name_is_shown_instead(monkeypatch, capsys, runs):
    save_artifact("eval", _fixture("eval.v1"), runs / "nightly-1")

    assert _show(monkeypatch, capsys, "nightly-1").out.startswith("path:       nightly-1\n")


@pytest.mark.parametrize("body", ["notes", "", "{}", '{"schema_version": "nope.v9"}'])
def test_a_file_of_the_run_ids_name_that_is_not_an_artifact_does_not_shadow_the_run(
        monkeypatch, capsys, runs, body):
    """#972: docs/runs.md says only a file ``runs show`` can open wins over a run_id."""
    (runs / "nightly-1").write_text(body, encoding="utf-8")

    assert _show(monkeypatch, capsys, "nightly-1").out.startswith("run_id:     nightly-1\n")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs are POSIX")
def test_a_fifo_of_the_run_ids_name_keeps_its_error_instead_of_the_run(monkeypatch, capsys, runs):
    """A FIFO is not opened, so its error is printed rather than the run silently listed."""
    os.mkfifo(runs / "nightly-1")

    assert _fails(monkeypatch, capsys, "nightly-1") == "Error: nightly-1 is not a regular file\n"


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0,
                    reason="POSIX permissions; root reads every file")
def test_an_unreadable_file_of_the_run_ids_name_keeps_its_error_instead_of_the_run(
        monkeypatch, capsys, runs):
    """It may be the run's artifact, so the reason is printed rather than the run listed."""
    (runs / "nightly-1").write_text("{}", encoding="utf-8")
    (runs / "nightly-1").chmod(0)
    try:
        err = _fails(monkeypatch, capsys, "nightly-1")
    finally:
        (runs / "nightly-1").chmod(0o644)

    assert err == "Error: nightly-1: cannot read: Permission denied\n"


def test_with_no_such_run_a_file_that_is_not_an_artifact_keeps_its_error(monkeypatch, capsys,
                                                                         runs):
    """#972: docs/runs.md: when no artifact has the run_id, a file under the root that is not an
    artifact (a text file) gets the error it got before."""
    (runs / "nightly-5").write_text("notes", encoding="utf-8")

    assert _fails(monkeypatch, capsys, "nightly-5") == (
        "Error: nightly-5 is not an artifact: it does not open with a schema_version\n")


def test_with_no_such_run_a_directory_or_an_outside_path_keeps_its_error(monkeypatch, capsys,
                                                                         runs):
    (runs / "nightly-3").mkdir()
    (runs.parent / "nightly-4").write_text("{}", encoding="utf-8")

    assert _fails(monkeypatch, capsys, "nightly-3") == (
        "Error: nightly-3 is a directory; runs show takes one artifact file\n")
    assert _fails(monkeypatch, capsys, "nightly-4") == (
        "Error: nightly-4 is not under the runs root results/\n")


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0,
                    reason="POSIX permissions; root searches every directory")
def test_a_name_that_cannot_be_looked_up_gets_the_reason_not_the_run_id_error(monkeypatch, capsys,
                                                                              runs):
    runs.chmod(0o600)
    try:
        err = _fails(monkeypatch, capsys, "e1.json")
    finally:
        runs.chmod(0o755)

    assert err == "Error: e1.json: cannot read: Permission denied\n"


def test_a_run_id_no_artifact_has_exits_2(monkeypatch, capsys, runs):
    assert _fails(monkeypatch, capsys, "nightly-3") == (
        "Error: no file nightly-3 under the runs root results/, and no artifact there has that "
        "run_id\n")
    assert _fails(monkeypatch, capsys, "Nightly-1").startswith("Error: no file Nightly-1 ")


def test_a_run_id_no_artifact_has_counts_the_files_that_could_not_be_read(monkeypatch, capsys,
                                                                          runs):
    (runs / "broken.json").write_text('{"schema_version": "eval.v1", "x": [', encoding="utf-8")

    assert _fails(monkeypatch, capsys, "nightly-3").endswith(
        "has that run_id; 1 entry under the root could not be read\n")


def test_an_input_kinds_stray_run_id_does_not_make_it_part_of_the_run(monkeypatch, capsys, runs):
    stray = {**_fixture("questions.v2"), "run_id": "nightly-2"}
    (runs / "q.json").write_text(json.dumps({"schema_version": "questions.v2", **stray}),
                                 encoding="utf-8")

    data = json.loads(_show(monkeypatch, capsys, "nightly-2", "--json").out)["data"]

    assert [row["path"] for row in data["artifacts"]] == ["e2.json"]


def test_a_run_names_the_files_that_could_not_be_read(monkeypatch, capsys, runs):
    (runs / "broken.json").write_text('{"schema_version": "eval.v1", "x": [', encoding="utf-8")

    lines = _show(monkeypatch, capsys, "nightly-2").out.splitlines()

    assert lines[2] == ("unreadable: 1 entry under the root, which may belong to it "
                        "(first: broken.json: not valid JSON: Expecting value at line 1)")


def test_the_kinds_of_a_run_are_sorted(monkeypatch, capsys, runs):
    monkeypatch.setenv("DOKIMI_RUN_ID", "nightly-5")
    save_artifact("eval", {**_fixture("eval.v1"), "evaluated_at": "2026-11-02T10:00:00Z"},
                  runs / "e5.json")
    save_artifact("arms", {**_fixture("arms.v1"), "generated_at": "2026-11-02T08:00:00Z"},
                  runs / "a5.json")

    lines = _show(monkeypatch, capsys, "nightly-5").out.splitlines()

    assert lines[1] == "artifacts:  2 (arms: 1, eval: 1)"
    assert [row.split()[-1] for row in lines[4:]] == ["e5.json", "a5.json"]


@pytest.mark.skipif(os.name == "nt", reason="Windows file names cannot hold control characters")
def test_a_run_names_the_first_unreadable_file_escaped_and_json_lists_them_all(
        monkeypatch, capsys, runs):
    for name in ("a\nbad.json", "b-bad.json"):
        (runs / name).write_text('{"schema_version": "eval.v1", "x": [', encoding="utf-8")

    lines = _show(monkeypatch, capsys, "nightly-2").out.splitlines()
    assert lines[2].startswith("unreadable: 2 entries under the root, which may belong to it "
                               "(first: a\\nbad.json: not valid JSON")

    doc = json.loads(_show(monkeypatch, capsys, "nightly-2", "--json").out)
    data = doc["data"]
    assert doc["status"] == "partial" and doc["reason"] == "2 entries under the root could not be read"
    assert [u["path"] for u in data["unreadable"]] == ["a\nbad.json", "b-bad.json"]
    assert data["unreadable"][0]["schema_version"] == "eval.v1"


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0,
                    reason="POSIX permissions; root lists every directory")
def test_a_run_id_under_a_root_that_cannot_be_listed_says_so(monkeypatch, capsys, runs):
    runs.chmod(0o311)  # searchable, so e1.json would open, but not listable
    try:
        err = _fails(monkeypatch, capsys, "nightly-1")
    finally:
        runs.chmod(0o755)

    assert err == ("Error: the runs root results/ cannot be listed, so run_id nightly-1 cannot be "
                   "looked up (cannot list: Permission denied)\n")
