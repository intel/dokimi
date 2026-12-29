# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Ablation variants and task-balanced effects over paired verifier outcomes."""

import json
import os
import stat
from pathlib import Path

import pytest

from dokimi.artifacts import load_artifact
from dokimi.cli import build_parser
from dokimi.digest import bytes_hex, tree_digest
from dokimi.files import InputError
from dokimi.harnesses.ablation_evidence import ablation_operations
from dokimi.harnesses.claim_ablation import paired_effects, prepare_ablation
from dokimi.harnesses.docker_solver import DockerSolverHarness
from dokimi.harnesses.models import HarnessResult
from dokimi.report.task_runs_report import render_task_runs_report

PROBE_EVIDENCE = Path(__file__).parent / "fixtures" / "artifacts" / "claim_probe_evidence.v1.json"


@pytest.fixture
def skill(tmp_path):
    root = tmp_path / "demo"
    root.mkdir()
    (root / "SKILL.md").write_bytes(
        b"---\r\ndescription: Test skill\r\n---\r\nRule\r\nQualifier\r\nControl\r\n\r\n"
    )
    (root / "notes.md").write_bytes(b"Reference\nAnother\n")
    (root / "evals").mkdir()
    return root


def _prepare(skill, **overrides):
    kwargs = dict(claim_id="rule1", category="mixed", target_lines="4:5", control_lines="6")
    return prepare_ablation(skill, (skill.parent if skill.is_dir() else skill.parent.parent) / "out", **(kwargs | overrides))


def test_exact_deletion_preserves_bytes_and_package(skill):
    original = (skill / "SKILL.md").read_bytes()
    plan = _prepare(skill / "SKILL.md")
    variants = skill.parent / "out" / "variants"
    assert plan["target_bytes"] == len(b"Rule\r\nQualifier\r\n")
    for role, removed in [
        ("full", b""), ("minus_claim", b"Rule\r\nQualifier\r\n"), ("minus_control", b"Control\r\n"),
    ]:
        variant = variants / role / "demo"
        assert (variant / "SKILL.md").read_bytes() == original.replace(removed, b"")
        assert (variant / "notes.md").read_bytes() == (skill / "notes.md").read_bytes()
        assert not (variant / "evals").exists()
    assert (skill / "SKILL.md").read_bytes() == original


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="requires Unix file permissions")
def test_read_only_skill_file_keeps_its_mode_in_all_variants(skill):
    source = skill / "SKILL.md"
    original = source.read_bytes()
    source.chmod(0o444)

    plan = _prepare(skill)

    for role, removed in (("full", b""), ("minus_claim", b"Rule\r\nQualifier\r\n"), ("minus_control", b"Control\r\n")):
        variant = skill.parent / "out" / plan["manifest"]["variants"][role]["directory"] / "SKILL.md"
        assert variant.read_bytes() == original.replace(removed, b"")
        assert stat.S_IMODE(variant.stat().st_mode) == 0o444
    assert source.read_bytes() == original
    assert stat.S_IMODE(source.stat().st_mode) == 0o444


def test_skill_file_input_accepts_an_internal_symlink(skill):
    entry = skill / "SKILL.md"
    original = entry.read_bytes()
    entry.rename(skill / "content.md")
    try:
        entry.symlink_to("content.md")
    except OSError:
        pytest.skip("file symlinks are unavailable")

    _prepare(entry)

    for role, removed in (("full", b""), ("minus_claim", b"Rule\r\nQualifier\r\n"), ("minus_control", b"Control\r\n")):
        variant = skill.parent / "out" / "variants" / role / "demo"
        assert (variant / "SKILL.md").read_bytes() == original.replace(removed, b"")
        assert (variant / "content.md").read_bytes() == (variant / "SKILL.md").read_bytes()
    assert entry.is_symlink() and entry.read_bytes() == original


def test_reference_deletion(skill):
    plan = _prepare(skill, source="notes.md", target_lines="1", control_lines="2")
    variant = Path(plan["arms"]["minus_claim"].split(":", 1)[1])
    assert (variant / "notes.md").read_bytes() == b"Another\n"
    assert (variant / "SKILL.md").read_bytes() == (skill / "SKILL.md").read_bytes()
    with pytest.raises(FileExistsError):
        _prepare(skill)


def test_reference_deletion_updates_hardlinked_source(skill):
    source = skill / "notes.md"
    try:
        (skill / "linked.md").hardlink_to(source)
    except OSError:
        pytest.skip("file hard links are unavailable")
    plan = _prepare(skill, source="linked.md", target_lines="1", control_lines="2")

    variant = Path(plan["arms"]["minus_claim"].split(":", 1)[1])
    assert (variant / "linked.md").read_bytes() == b"Another\n"
    assert (variant / "notes.md").read_bytes() == b"Another\n"
    assert source.read_bytes() == b"Reference\nAnother\n"


def test_thematic_break_does_not_open_frontmatter(skill):
    (skill / "notes.md").write_bytes(b"-----\nRule\n---\nControl\n")
    _prepare(skill, source="notes.md", target_lines="2", control_lines="4")
    variant = skill.parent / "out" / "variants" / "minus_claim" / "demo" / "notes.md"
    assert variant.read_bytes() == b"-----\n---\nControl\n"


@pytest.mark.parametrize("options", [
    {"claim_id": " "}, {"control_lines": "5"}, {"target_lines": "2"},
    {"target_lines": "7"}, {"target_lines": "3:15"}, {"target_lines": "6:4"},
    {"source": "../other.md"}, {"source": "evals/answers.md"},
])
def test_invalid_deletions_create_no_variants(skill, options):
    with pytest.raises(ValueError):
        _prepare(skill, **options)
    assert not (skill.parent / "out").exists()


def _args(skill, output, *flags):
    task = skill.parent / "verify"
    (task / "tests").mkdir(parents=True, exist_ok=True)
    (task / "instruction.md").write_text("Update the record.")
    (task / "task.toml").write_text("[metadata]\n")
    return build_parser().parse_args([
        "tasks", "ablate", "--tasks-root", str(task.parent), "--tasks", task.name,
        "--skill", str(skill), "--claim-id", "rule1",
        "--target-lines", "4:5", "--control-lines", "6", "--model", "test-model",
        "--out-dir", str(output), "--dry-run", "--reps", "2", *flags,
    ])


def test_cli_dry_run_writes_four_arms_without_effect(skill, capsys):
    output = skill.parent / "out"
    args = _args(skill, output)
    args.json = True
    args.func(args)
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["schema_version"] == "cli_output.v1"
    assert envelope["kind"] == "tasks ablate"
    data = json.loads((output / "task_runs.json").read_text())
    assert len(data["results"]) == 8
    assert data["claim_ablation"]["claim_id"] == "rule1"
    assert data["claim_ablation"]["category"] == "unmeasured"
    manifest = data["claim_ablation"]["manifest"]
    assert manifest["target_sha256"] == bytes_hex(b"Rule\r\nQualifier\r\n")
    assert manifest["control_sha256"] == bytes_hex(b"Control\r\n")
    variant = manifest["variants"]["minus_claim"]
    assert variant["directory"] == "variants/minus_claim/demo"
    assert variant["tree_sha256"] == tree_digest(output / variant["directory"], tracked={})
    assert manifest["tasks"]["verify"]["task_sha256"]
    assert manifest["tasks"]["verify"]["verifier_sha256"]
    assert manifest["dry_run"] is True and str(output) not in json.dumps(manifest)
    assert data["baseline_harness"] == "docker-claude"
    assert paired_effects(data)["complete"] == 0
    assert "No agent behavior" in (output / "task_runs.md").read_text()


def test_refuse_nested_output_and_duplicate_tasks(skill):
    args = _args(skill, skill / "out")
    with pytest.raises(InputError, match="outside"):
        args.func(args)
    args.tasks = "verify,verify"
    with pytest.raises(InputError, match="Repeated task"):
        args.func(args)


def _evidence_command(skill, path):
    return _args(skill, skill.parent / "out", "--probe-evidence", str(path))


def test_frozen_evidence_derives_mixed_with_separate_agreement_axes(skill):
    args = _evidence_command(skill, PROBE_EVIDENCE)
    args.func(args)
    out = Path(args.output_dir)
    artifact = load_artifact("task_runs", out / "task_runs.json")
    plan = artifact["claim_ablation"]
    evidence = plan["probe_evidence"]
    assert plan["category"] == evidence["category"] == "mixed"
    assert evidence["artifact"] == load_artifact("claim_probe_evidence", PROBE_EVIDENCE)
    assert evidence["sha256"] == bytes_hex(PROBE_EVIDENCE.read_bytes())
    assert evidence["agreement"] == {
        "probes": {"same": 3, "scored": 7, "planned": 12},
        "repeats": {"same": 2, "scored": 3, "planned": 6},
        "judges": {"same": 3, "scored": 4, "planned": 6},
    }
    assert "| `rule1` | mixed | mixed | 3/7 (12) | 3/4 (6) | 2/3 (6) | 0/2 | 0 | — |" in (
        out / "task_runs.md").read_text()


@pytest.mark.parametrize(("labels", "expected"), [
    ({"first-judge": "redundant", "second-judge": "redundant"}, "redundant"),
    ({"first-judge": "redundant", "second-judge": None}, "unmeasured"),
    ({}, "unmeasured"),
])
def test_probe_evidence_requires_every_planned_grade_for_unanimity(skill, labels, expected):
    path = skill.parent / "evidence.json"
    data = load_artifact("claim_probe_evidence", PROBE_EVIDENCE)
    data.update(repeats=["archival"], probes={"direct": {"archival": labels}})
    path.write_text(json.dumps(data))
    args = _evidence_command(skill, path)
    args.func(args)
    out = Path(args.output_dir)
    plan = load_artifact("task_runs", out / "task_runs.json")["claim_ablation"]
    assert plan["category"] == plan["probe_evidence"]["category"] == expected
    assert plan["probe_evidence"]["agreement"]["judges"] == {
        "same": int(expected == "redundant"), "scored": int(expected == "redundant"), "planned": 1,
    }
    assert "| — | 0/2 | 0 | — |" in (out / "task_runs.md").read_text()


@pytest.mark.parametrize(("edit", "message"), [
    ({"schema_version": "claim_probe_evidence.v0"}, "artifact validation failed"),
    ({"model": "different-model"}, "claim_id and model must match"),
    ({"claim_id": "wrong-rule"}, "claim_id and model must match"),
    ({"source": "wrong.md"}, "source does not match"),
    ({"source_sha256": "1" * 64}, "source_sha256 does not match"),
    ({"target_sha256": "1" * 64}, "target_sha256 does not match"),
    ({"judges": ["first-judge"]}, "undeclared judges"),
    ({"repeats": ["fresh"]}, "undeclared repeats"),
    ({"probes": {"wrong": {"fresh": {"first-judge": "unknown"}}}}, "artifact validation failed"),
])
def test_probe_evidence_refuses_mismatches_before_creating_variants(skill, edit, message):
    path = skill.parent / "evidence.json"
    path.write_text(json.dumps(load_artifact("claim_probe_evidence", PROBE_EVIDENCE) | edit))
    args = _evidence_command(skill, path)
    with pytest.raises(InputError, match=message):
        args.func(args)
    assert not Path(args.output_dir).exists()


@pytest.mark.parametrize("raw", [None, "", "[]", "null", "{}"])
def test_probe_evidence_refuses_unavailable_or_malformed_json(skill, raw):
    path = skill.parent / "evidence.json"
    if raw is not None:
        path.write_text(raw)
    args = _evidence_command(skill, path)
    with pytest.raises(InputError, match="--probe-evidence"):
        args.func(args)
    assert not Path(args.output_dir).exists()


def test_paired_task_weighting_excludes_incomplete_blocks(skill):
    plan = _prepare(skill)
    rows = [
        {"task": task, "repeat": rep, "harness": harness, "metrics": {},
         "passed": role == "full" or (role == "minus_claim" and task == "a")}
        for task in ("a", "b") for rep in (1, 2)
        for role, harness in plan["arms"].items()
    ]
    rows[-1]["metrics"] = {"solver_error": "failed"}
    data = {
        "claim_ablation": plan, "tasks": [{"name": "a"}, {"name": "b"}],
        "results": rows, "repeats": 2,
    }
    result = paired_effects(data)
    assert (result["complete"], result["planned"], result["tasks"]) == (3, 4, 2)
    assert result["rates"] == {"full": 1, "minus_claim": 0.5, "minus_control": 0, "no_skill": 0}
    assert "| minus_claim | 50.0% | +50.0% |" in render_task_runs_report(data)
    rows.append(rows[0])
    with pytest.raises(ValueError, match="duplicate"):
        paired_effects(data)


def test_balanced_order_occupies_every_position_once(skill):
    args = _args(skill, skill.parent / "balanced")
    args.order_seed = 56
    args.repeats = 4
    args.func(args)
    data = json.loads((Path(args.output_dir) / "task_runs.json").read_text())
    assert data["claim_ablation"]["order_seed"] == 56
    results = data["results"]
    plan = data["claim_ablation"]
    order = plan["manifest"]["tasks"]["verify"]["order"]
    assert [plan["arms"][entry["arm"]] for entry in order] == [row["harness"] for row in results]
    assert [entry["repeat"] for entry in order] == [row["repeat"] for row in results]
    assert [r["repeat"] for r in results] == [n for n in range(1, 5) for _ in range(4)]
    for pos in range(4):
        assert {row["harness"] for row in results[pos::4]} == set(data["harnesses"])


def _stream(kind):
    start = {"type": "system", "subtype": "init", "claude_code_version": "2.1.357"}
    read = {"type": "tool_use", "name": "Read", "id": "one",
            "input": {"file_path": "/opt/claude-plugins/skills/demo/SKILL.md"}}
    write = {"type": "tool_use", "name": "Write"}
    got = {"type": "tool_result", "tool_use_id": "one", "is_error": kind == "minus_control"}
    receipt, edit = _event("user", got), _event("assistant", write)
    steps = [edit, receipt] if kind == "minus_claim" else [receipt, edit]
    end = {"type": "result", "subtype": "error_max_budget_usd" if kind == "minus_claim" else "success"}
    events = [start, _event("assistant", read), *steps, end]
    return "\n".join(json.dumps(event) for event in events)


def _event(kind, block):
    return {"type": kind, "message": {"content": [block]}}


@pytest.mark.parametrize("linked", [False, True])
def test_cli_ablation_replays_saved_metrics_after_move(skill, monkeypatch, linked):
    output = skill.parent / "out"
    args = _args(skill, output, "--max-usd-per-cell", "0.5")
    if linked:
        path = skill.parent / "evidence.json"
        path.write_bytes(PROBE_EVIDENCE.read_bytes())
        args.probe_evidence = str(path)
        args.category = "added"
    args.dry_run = False

    def fake_run(harness, task, *, model, output_dir, dry_run):
        assert harness.max_budget_usd == 0.5
        assert not dry_run
        output_dir.mkdir(parents=True)
        command = harness._claude_args(task, None, None, model, output_dir)
        assert command[command.index("--max-budget-usd") + 1] == "0.5"
        kind = Path(harness.skill_path).parent.name if harness.skill_path else "no_skill"
        (output_dir / "solver.jsonl").write_text(_stream(kind))
        timeout = kind == "no_skill"
        metrics = {"solver_timeout": "hit wall time"} if timeout else {"treatment": {"plugin": "demo"}, "cost_usd": 0.3}
        # A timed-out stream should have no result event, even if a fixture wrote one above.
        if timeout:
            (output_dir / "solver.jsonl").write_text(_stream(kind).rsplit("\n", 1)[0])
        passed = kind in ("full", "minus_control")
        return HarnessResult(harness.harness_id, task.name, command, 124 if timeout else 0,
                             1.0, float(passed), passed, output_dir=str(output_dir), metrics=metrics)

    monkeypatch.setattr(DockerSolverHarness, "run", fake_run)
    args.func(args)
    data = load_artifact("task_runs", output / "task_runs.json")
    assert data["claim_ablation"]["manifest"]["max_budget_usd"] == 0.5
    assert data["claim_ablation"]["manifest"]["tasks"]["verify"]["solve_timeout_sec"] == 600
    report = (output / "task_runs.md").read_text()
    output.rename(skill.parent / "moved")
    ops = ablation_operations(data)
    assert ops["full"]["source_reads_before_edit"] == "2/2"
    assert ops["minus_claim"]["source_reads"] == "2/2"
    assert ops["minus_claim"]["source_reads_before_edit"] == "0/2"
    assert ops["minus_claim"]["budget_stops"] == 2
    assert ops["minus_control"]["source_reads"] == "0/2"
    assert ops["no_skill"]["timeouts"] == 2 and ops["no_skill"]["priced"] == 0
    if linked:
        path.unlink()
        assert "| `rule1` | added | mixed | 3/7 (12) | 3/4 (6) | 2/3 (6) | 2/2 | 1 | +100.0 pp |" in report
    else:
        assert "**+100.0 percentage points**" in report
    assert "Execution and exposure" in report
    assert render_task_runs_report(data).strip() == report.strip()
