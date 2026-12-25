# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Ablation variants and task-balanced effects over paired verifier outcomes."""

import json
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.files import InputError
from dokimi.harnesses.claim_ablation import paired_effects, prepare_ablation
from dokimi.report.task_runs_report import render_task_runs_report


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


def test_reference_deletion(skill):
    plan = _prepare(skill, source="notes.md", target_lines="1", control_lines="2")
    variant = Path(plan["arms"]["minus_claim"].split(":", 1)[1])
    assert (variant / "notes.md").read_bytes() == b"Another\n"
    assert (variant / "SKILL.md").read_bytes() == (skill / "SKILL.md").read_bytes()
    with pytest.raises(FileExistsError):
        _prepare(skill)


@pytest.mark.parametrize("options", [
    {"claim_id": " "}, {"control_lines": "5"}, {"target_lines": "2"},
    {"target_lines": "7"}, {"target_lines": "3:15"}, {"target_lines": "6:4"},
    {"source": "../other.md"}, {"source": "evals/answers.md"},
])
def test_invalid_deletions_create_no_variants(skill, options):
    with pytest.raises(ValueError):
        _prepare(skill, **options)
    assert not (skill.parent / "out").exists()


def _args(skill, output):
    task = skill.parent / "verify"
    (task / "tests").mkdir(parents=True, exist_ok=True)
    (task / "instruction.md").write_text("Update the record.")
    (task / "task.toml").write_text("[metadata]\n")
    return build_parser().parse_args([
        "tasks", "ablate", "--tasks-root", str(task.parent), "--tasks", task.name,
        "--skill", str(skill), "--claim-id", "rule1", "--category", "mixed",
        "--target-lines", "4:5", "--control-lines", "6", "--model", "test-model",
        "--out-dir", str(output), "--dry-run", "--reps", "2",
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
    assert [r["repeat"] for r in results] == [n for n in range(1, 5) for _ in range(4)]
    for pos in range(4):
        assert {row["harness"] for row in results[pos::4]} == set(data["harnesses"])
