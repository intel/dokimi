# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The reviewed revision path in docs/start/create-skill.md."""

import json

import pytest

from dokimi.cli import parse_args
from dokimi.eval.checklist import ASK_COVERED
from dokimi.llm import prompt_text
from scripts.retest_skill_pilot import main
from scripts.run_skill_pilot import main as pilot


@pytest.fixture
def revision(tmp_path, demo_skill, fake_llm, capsys):
    source = tmp_path / "evals.json"
    source.write_text(json.dumps({"skill_name": "demo-skill", "evals": [{
        "id": 1, "prompt": "Can I release a new version?",
        "expectations": ["Requests explicit approval from the product owner before publishing the revised package."],
    }]}), encoding="utf-8")
    questions = tmp_path / "questions.json"
    args = parse_args(["eval", "import", str(source), "--out", str(questions)])
    args.func(args)

    def respond(request):
        text = prompt_text(request)
        if request.provider == "openai":
            return "Get approval." if "Check authorization." in text else "Go ahead."
        approved = "\n\nANSWER:\nGet approval.\n" in text
        return "YES" if approved == (ASK_COVERED in text) else "NO"

    fake_llm.respond = respond
    first = tmp_path / "first"
    routes = ["--model", "openai/gpt-4.1-mini", "--judge", "anthropic/claude-sonnet-4-6"]
    assert pilot(["--skill", str(demo_skill), "--questions", str(questions), "--out-dir", str(first),
                  "--max-output-tokens", "451", *routes, "--execute", "--max-usd", "1"]) == 0
    questions.unlink()
    entry = demo_skill / "SKILL.md"
    entry.write_text(entry.read_text(encoding="utf-8").replace("A minimal", "Use when testing a minimal")
                     + "\nCheck authorization.\n", encoding="utf-8")
    capsys.readouterr()
    return ["--pilot", str(first), "--skill", str(demo_skill), "--out-dir", str(tmp_path / "second"), *routes]


def test_preview_and_compare_matching_snapshot(revision, tmp_path, fake_llm, capsys):
    count = len(fake_llm.requests)
    assert main(revision) == 0
    preview = capsys.readouterr().out
    assert "Plan only" in preview and "451 tokens" in preview
    assert len(fake_llm.requests) == count and not (tmp_path / "second").exists()
    assert main([*revision, "--execute", "--max-usd", "1"]) == 0
    report = capsys.readouterr().out
    assert "## Next decision" in report and "Gain" in report
    assert (tmp_path / "second/pilot.md").is_file()


@pytest.mark.parametrize("flag", ["--model", "--judge"])
def test_route_change_stops_before_spend(revision, flag, fake_llm, capsys):
    count = len(fake_llm.requests)
    revision[revision.index(flag) + 1] = "openai/gpt-4.1"
    assert main([*revision, "--execute", "--max-usd", "1"]) == 2
    assert f"{flag} must match" in capsys.readouterr().err
    assert len(fake_llm.requests) == count


def test_leaked_revision_stops_before_spend(revision, demo_skill, fake_llm):
    count = len(fake_llm.requests)
    with (demo_skill / "SKILL.md").open("a", encoding="utf-8") as stream:
        stream.write("Requests explicit approval from the product owner before publishing the revised package.\n")
    with pytest.raises(SystemExit) as error:
        main([*revision, "--execute", "--max-usd", "1"])
    assert error.value.code == 1
    assert len(fake_llm.requests) == count


def test_no_execution_without_budget(revision, fake_llm):
    count = len(fake_llm.requests)
    with pytest.raises(SystemExit) as error:
        main([*revision, "--execute"])
    assert error.value.code == 2
    assert len(fake_llm.requests) == count


def test_changed_snapshot_stops_before_spend(revision, tmp_path, fake_llm, capsys):
    path = tmp_path / "first/questions.json"
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    # The same questions in other bytes: the grading digest still matches, the plan's file hash does not.
    path.write_text(json.dumps(snapshot, indent=4), encoding="utf-8")
    count = len(fake_llm.requests)
    assert main([*revision, "--execute", "--max-usd", "1"]) == 2
    assert "differs from the answer plan" in capsys.readouterr().err
    assert len(fake_llm.requests) == count


@pytest.mark.parametrize("style", [None, "wrapped"])
def test_changed_prompt_style_stops_before_spend(revision, tmp_path, fake_llm, capsys, style):
    path = tmp_path / "first/questions.json"
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    case = snapshot["questions"][0]
    assert case.pop("prompt_style") == "verbatim"
    if style:
        case["prompt_style"] = style
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    count = len(fake_llm.requests)
    assert main([*revision, "--execute", "--max-usd", "1"]) == 2
    assert "answer plan" in capsys.readouterr().err
    assert len(fake_llm.requests) == count


def test_moved_pilot_reads_only_the_local_snapshot(revision, tmp_path):
    moved = tmp_path / "moved"
    (tmp_path / "first").rename(moved)
    revision[1] = str(moved)
    assert main(revision) == 0


def test_foreign_plan_stops_before_spend(revision, tmp_path, fake_llm, capsys):
    path = tmp_path / "first/arms/plan.v1.json"
    plan = json.loads(path.read_text(encoding="utf-8"))
    plan["run_id"] = "another-run"
    path.write_text(json.dumps(plan), encoding="utf-8")
    count = len(fake_llm.requests)
    assert main([*revision, "--execute", "--max-usd", "1"]) == 2
    assert "answer plan" in capsys.readouterr().err
    assert len(fake_llm.requests) == count


@pytest.mark.parametrize("change", [{"max_iterations": 3}, {"temperature": 0.0}, {"session_turns": 2}])
def test_changed_run_config_stops_before_spend(revision, tmp_path, fake_llm, capsys, change):
    path = tmp_path / "first/reference-scored.arms.v1.json"
    run = json.loads(path.read_text(encoding="utf-8"))
    run["run_config"].update(change)
    path.write_text(json.dumps(run), encoding="utf-8")
    count = len(fake_llm.requests)
    assert main([*revision, "--execute", "--max-usd", "1"]) == 2
    assert "run_config differs" in capsys.readouterr().err
    assert len(fake_llm.requests) == count
