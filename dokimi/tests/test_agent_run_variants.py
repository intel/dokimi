# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""`agent run --compare EDITED=ORIGINAL`: an edited skill and its original on the same cells (AC-J02-005).

The fields and the outcome rule are those of docs/coding-harnesses.md, "Compare an edited skill with its original".
"""

from __future__ import annotations

import json
import sys

import pytest

from dokimi import cli, cli_flags
from dokimi.agent_run.helpers import Helper
from dokimi.agent_run.runner import Run
from dokimi.agent_run.variants import variant_effects, task_outcome
from dokimi.artifacts import validate_artifact
from dokimi.files import InputError


def _rows(points: dict[str, dict[str, list[int | None]]], agent: str = "claude-code") -> list[dict]:
    """Session rows: ``points[arm][task]`` lists one value per repeat; ``None`` is an unscored session."""
    return [{"task": task, "group": "Core", "agent": agent, "model": "m", "arm": arm, "repeat": rep,
             "verdict": "INCONCLUSIVE" if value is None else "PASS", "claimed": True, "points": value}
            for arm, tasks in points.items() for task, values in tasks.items()
            for rep, value in enumerate(values, 1)]


def _one(rows: list[dict], repeats: int = 2) -> dict:
    comparison, = variant_effects(rows, (("edited", "original"),), repeats)
    return comparison


def test_an_edit_better_on_every_task_is_improved_with_its_interval():
    row = _one(_rows({"original": {"a": [50, 50], "b": [40, 60], "c": [70, 70]},
                      "edited": {"a": [80, 70], "b": [80, 80], "c": [90, 100]}}))
    assert row["per_task"] == [{"task": "a", "pairs": 2, "effect": 0.25}, {"task": "b", "pairs": 2, "effect": 0.3},
                               {"task": "c", "pairs": 2, "effect": 0.25}]
    assert row["effect"] == pytest.approx(0.2667, abs=1e-4)
    assert 0 < row["ci95"][0] < row["effect"] < row["ci95"][1]
    assert row["outcome"] == "improved"
    assert (row["paired_tasks"], row["paired_sessions"], row["planned_sessions"], row["coverage"]) == (3, 6, 6, 1.0)
    assert (row["reference_credit"], row["treated_credit"]) == (pytest.approx(0.5667, abs=1e-4),
                                                                pytest.approx(0.8333, abs=1e-4))


def test_a_mixed_edit_is_no_change_and_a_worse_one_regressed():
    """A null or negative effect is a measured result (AC-J02-003), not an error."""
    mixed = _one(_rows({"original": {"a": [50, 50], "b": [50, 50], "c": [50, 50]},
                        "edited": {"a": [90, 90], "b": [10, 10], "c": [60, 40]}}))
    assert mixed["ci95"][0] < 0 < mixed["ci95"][1]
    assert mixed["outcome"] == "no_change"
    worse = _one(_rows({"original": {"a": [90, 90], "b": [80, 90], "c": [70, 70]},
                        "edited": {"a": [40, 50], "b": [50, 40], "c": [30, 20]}}))
    assert worse["ci95"][1] < 0
    assert worse["outcome"] == "regressed"


def test_one_paired_task_has_no_interval_and_is_inconclusive():
    row = _one(_rows({"original": {"a": [10, 20]}, "edited": {"a": [90, 100]}}))
    assert (row["effect"], row["ci95"], row["interval"], row["outcome"]) == (0.8, None, None, "inconclusive")


def test_a_cell_unscored_on_either_side_is_left_out_of_the_pairs():
    row = _one(_rows({"original": {"a": [50, None], "b": [50, 50], "c": [50, 50]},
                      "edited": {"a": [100, 100], "b": [None, 60], "c": [60, 60]}}))
    assert row["per_task"] == [{"task": "a", "pairs": 1, "effect": 0.5}, {"task": "b", "pairs": 1, "effect": 0.1},
                               {"task": "c", "pairs": 2, "effect": 0.1}]
    assert (row["paired_sessions"], row["coverage"]) == (4, 0.6667)
    assert row["ci95"] is not None
    assert row["outcome"] == "inconclusive", "below 70% paired coverage no outcome is read"


def test_an_inconclusive_session_is_not_paired_even_with_points():
    rows = _rows({"original": {"a": [50, 50], "b": [50, 50]}, "edited": {"a": [90, 90], "b": [90, 90]}})
    rows[-1]["verdict"] = "INCONCLUSIVE"
    assert _one(rows)["paired_sessions"] == 3


def test_routes_of_one_agent_with_two_models_are_compared_apart():
    rows = _rows({"original": {"a": [50, 50], "b": [50, 50]}, "edited": {"a": [90, 90], "b": [90, 90]}})
    rows += [dict(row, model="m2", points=50) for row in rows]
    first, second = variant_effects(rows, (("edited", "original"),), 2)
    assert [(row["model"], row["effect"]) for row in (first, second)] == [("m", pytest.approx(0.4)), ("m2", 0.0)]


def test_a_per_task_effect_is_rounded_to_four_places():
    row = _one(_rows({"original": {"a": [50, 50, 50], "b": [50, 50, 50]},
                      "edited": {"a": [60, 60, 50], "b": [60, 60, 50]}}), repeats=3)
    assert [task["effect"] for task in row["per_task"]] == [0.0667, 0.0667]
    assert row["effect"] == pytest.approx(0.2 / 3)


def test_compare_is_recorded_as_a_repeatable_flag():
    concept = next(c for c in cli_flags.CONCEPTS if c.name == "usage_evidence")
    assert next(flag for flag in concept.canonical if flag.spelling == "--compare").repeatable


def test_a_failed_session_with_no_rubric_points_is_not_paired():
    rows = _rows({"original": {"a": [50, 50], "b": [50, 50]}, "edited": {"a": [90, 90], "b": [90, 90]}})
    rows[-1].update(verdict="FAIL", points=None)
    assert _one(rows)["paired_sessions"] == 3


def test_an_interval_of_two_tasks_is_clipped_to_the_credit_range():
    """Rubric credit is in [0, 1], so a difference cannot leave [-1, 1]; two tasks give a wide t interval."""
    row = _one(_rows({"original": {"a": [0, 0], "b": [50, 50]}, "edited": {"a": [90, 90], "b": [60, 60]}}))
    assert row["ci95"] == [-1.0, 1.0]
    assert row["outcome"] == "no_change"


@pytest.mark.parametrize(("gains", "expected"), [((2, 3), "no_change"), ((1,) * 6, "improved")])
def test_the_outcome_reads_the_unrounded_interval(gains, expected):
    """One-point gains in a few of 250 repeats: per-task effects of 0.00004 to 0.00012, below 4-place rounding.

    Rounded, (2, 3) became two equal effects of 0.0001, a point interval above 0, and six gains of 1 a point at 0.0.
    """
    repeats = 250
    tasks = "abcdef"[:len(gains)]
    original = {task: [50] * repeats for task in tasks}
    edited = {task: [51] * k + [50] * (repeats - k) for task, k in zip(tasks, gains, strict=True)}
    row = _one(_rows({"original": original, "edited": edited}), repeats)
    assert row["outcome"] == expected
    assert row["effect"] == pytest.approx(sum(gains) / len(gains) * 0.01 / repeats)
    if expected == "no_change":
        assert row["ci95"][0] < 0 < row["ci95"][1]
    else:
        assert row["ci95"][0] > 0


@pytest.mark.parametrize(("tasks", "expected"), [(2, "inconclusive"), (5, "inconclusive"), (6, "improved")])
def test_tasks_that_all_moved_alike_are_read_only_from_six(tasks, expected):
    """Equal per-task effects give a zero-width interval: it is a sign test, which needs 6 tasks at 5%.

    docs/coding-harnesses.md, "Compare an edited skill with its original": `inconclusive` below six tasks.
    """
    names = "abcdef"[:tasks]
    row = _one(_rows({"original": {t: [0] for t in names}, "edited": {t: [100] for t in names}}), repeats=1)
    assert row["ci95"] == [1.0, 1.0]
    assert row["outcome"] == expected


def test_a_zero_width_interval_below_zero_is_not_read_on_two_tasks():
    row = _one(_rows({"original": {"a": [60, 60], "b": [70, 70]}, "edited": {"a": [40, 40], "b": [50, 50]}}))
    assert row["ci95"] == [pytest.approx(-0.2), pytest.approx(-0.2)]
    assert row["outcome"] == "inconclusive"


def test_the_credits_are_means_over_tasks_as_the_effect_is():
    """Three pairs of +0.5 on a and one of -0.5 on b: the effect is 0, and so is treated minus reference credit."""
    row = _one(_rows({"original": {"a": [0, 0, 0], "b": [100, None, None]},
                      "edited": {"a": [50, 50, 50], "b": [50, None, None]}}), repeats=3)
    assert row["effect"] == pytest.approx(0.0)
    assert (row["reference_credit"], row["treated_credit"]) == (0.5, 0.5)


def test_an_arm_with_no_scored_cell_has_no_effect():
    row = _one(_rows({"original": {"a": [None, None], "b": [None, None]}, "edited": {"a": [50, 50], "b": [50, 50]}}))
    assert (row["effect"], row["reference_credit"], row["treated_credit"], row["outcome"]) == (
        None, None, None, "inconclusive")


def test_a_session_of_ambiguous_repeat_identity_is_not_paired():
    """As in Usage: an archived row whose repeat slot is a guess pairs with nothing."""
    rows = _rows({"original": {"a": [50, 50], "b": [50, 50]}, "edited": {"a": [90, 90], "b": [90, 90]}})
    rows[0]["repeat_identity"] = "ambiguous"
    row = _one(rows)
    assert row["per_task"][0] == {"task": "a", "pairs": 1, "effect": 0.4}
    assert row["paired_sessions"] == 3


def test_a_run_a_cap_stopped_has_no_variants(tmp_path, scripted_sessions):
    """docs/coding-harnesses.md: "A run that a cap stopped has no `variants`"."""
    from dokimi.agent_run.adapters import Route
    from dokimi.agent_run.runner import Agent
    from dokimi.harnesses.tasks import load_task

    tasks = [load_task(path) for path in sorted(_catalog(tmp_path / "tasks", ("a", "b")).iterdir())]
    helpers = (Helper("original", _skill(tmp_path / "original", "v1\n")),
               Helper("edited", _skill(tmp_path / "edited", "v2\n")))
    run = Run(tasks, [Agent("claude-code", "m")], Route("litellm", None, None), "host", 1, tmp_path / "out",
              helpers=helpers, compare=(("edited", "original"),),
              before_session=lambda rows: ("call_cap", "stopped") if len(rows) >= 2 else None)
    result = run.execute()
    assert result["partial"]["reason"] == "call_cap"
    assert "variants" not in result
    whole = Run(tasks, [Agent("claude-code", "m")], Route("litellm", None, None), "host", 1, tmp_path / "out2",
                helpers=helpers, compare=(("edited", "original"),)).execute()
    assert len(whole["variants"]) == 1


def test_each_agent_route_is_compared_on_its_own_cells():
    original = {"a": [50, 50], "b": [50, 50], "c": [50, 50]}
    rows = (_rows({"original": original, "edited": {"a": [90, 90], "b": [80, 90], "c": [90, 90]}}, "claude-code")
            + _rows({"original": original, "edited": {"a": [10, 20], "b": [20, 10], "c": [10, 10]}}, "codex"))
    claude, codex = variant_effects(rows, (("edited", "original"),), 2)
    assert (claude["agent"], claude["outcome"]) == ("claude-code", "improved")
    assert (codex["agent"], codex["outcome"]) == ("codex", "regressed")


@pytest.mark.parametrize(("ci95", "coverage", "expected"), [
    ([0.01, 0.2], 0.7, "improved"),
    ([0.0, 0.2], 1.0, "no_change"),
    ([-0.2, -0.01], 1.0, "regressed"),
    ([-0.2, 0.0], 1.0, "no_change"),
    ([0.01, 0.2], 0.69, "inconclusive"),
    ([float("nan"), 0.2], 1.0, "inconclusive"),
    ([0.01, float("inf")], 1.0, "inconclusive"),
    ([0.01, 0.2], float("nan"), "inconclusive"),
    (None, 1.0, "inconclusive"),
])
def test_the_outcome_reads_the_interval_against_zero(ci95, coverage, expected):
    assert task_outcome(ci95, coverage, tasks=2, constant=False) == expected


@pytest.mark.parametrize(("pairs", "helpers", "message"), [
    ((("edited", "missing"),), ("edited",), "no --helper declares: missing"),
    ((("edited", "edited"),), ("edited",), "compares a helper with itself"),
    ((("edited", "original"), ("edited", "original")), ("edited", "original"), "can be given once"),
    ((("edited", "original"),), (), "no --helper declares: edited, original"),
])
def test_a_comparison_the_run_cannot_measure_is_refused_before_any_session(tmp_path, pairs, helpers, message):
    for name in helpers:
        (tmp_path / name / "workspace").mkdir(parents=True)
        (tmp_path / name / "workspace" / "SKILL.md").write_text("skill\n", encoding="utf-8")
    run = Run([], [], None, "host", 1, tmp_path / "out",  # type: ignore[arg-type] - never reaches a session
              helpers=tuple(Helper(name, tmp_path / name) for name in helpers) or None, compare=pairs)
    with pytest.raises(InputError, match=message):
        run.execute()
    assert not (tmp_path / "out").exists()


def _catalog(root, names):
    for name in names:
        task = root / name
        task.mkdir(parents=True)
        (task / "instruction.md").write_text("Run a fit", encoding="utf-8")
        (task / "task.toml").write_text(
            '[metadata]\nusage_group = "Core"\n[verifier]\nhost_command = ["{python}", "{task_path}/checker.py"]\n',
            encoding="utf-8")
        (task / "checker.py").write_text("", encoding="utf-8")
    return root


def _skill(root, text):
    (root / "workspace" / ".claude" / "skills" / "fit").mkdir(parents=True)
    (root / "workspace" / ".claude" / "skills" / "fit" / "SKILL.md").write_text(text, encoding="utf-8")
    return root


def _exit_code() -> int:
    """``cli.main()``'s exit code: 0 when it returns, as a run with nothing failed or unread does."""
    try:
        cli.main()
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else 1
    return 0


POINTS = {"base": {"a": 40, "b": 40, "c": 40}, "original": {"a": 60, "b": 50, "c": 70},
          "edited": {"a": 80, "b": 75, "c": 90}}


@pytest.fixture
def scripted_sessions(monkeypatch):
    """Score each session from :data:`POINTS` by arm and task, so no agent or checker runs."""
    from dokimi.agent_run import runner

    monkeypatch.setattr(runner, "check_controls", lambda tasks, *args, **kwargs: {
        "tasks": [{"task": task.name, "status": "PASS"} for task in tasks]})

    def session(self, task, agent, rep, adapter, session_id, control, helper=None):
        arm = helper.name if helper else "base"
        return {"task": task.name, "agent": agent.name, "model": agent.model, "group": "Core", "repeat": rep,
                "arm": arm, "points": POINTS[arm][task.name] + rep, "verdict": "PASS", "claimed": True,
                "false_success": False, "transcript": None}

    monkeypatch.setattr(runner.Run, "session", session)


@pytest.mark.outcome("cjm-variant-compare")
def test_one_agent_run_measures_the_edit_against_its_original(tmp_path, monkeypatch, capsys, scripted_sessions):
    """AC-J02-005: both skills on the same task set, agent, model and repeats in one step, with the interval."""
    tasks = _catalog(tmp_path / "tasks", ("a", "b", "c"))
    original, edited = _skill(tmp_path / "original", "v1\n"), _skill(tmp_path / "edited", "v2\n")
    out = tmp_path / "runs"
    monkeypatch.setattr(sys, "argv", [
        "dokimi", "agent", "run", "--tasks", str(tasks), "--agent", "claude-code=m", "--reps", "2",
        "--arms", "base,assets", "--helper", f"original={original}", "--helper", f"edited={edited}",
        "--compare", "edited=original", "--out-dir", str(out)])

    assert _exit_code() == 0
    saved = json.loads((out / "agent-run.json").read_text(encoding="utf-8"))
    validate_artifact("agent_run", saved)
    row, = saved["variants"]
    assert (row["treated"], row["reference"], row["agent"], row["model"]) == ("edited", "original", "claude-code", "m")
    assert {s["arm"] for s in saved["sessions"]} == {"base", "original", "edited"}
    assert (row["paired_tasks"], row["paired_sessions"]) == (3, 6)
    assert row["effect"] == pytest.approx(0.2167, abs=1e-4)
    assert row["ci95"][0] > 0
    assert row["outcome"] == "improved"
    assert "edited vs original, claude-code=m: credit effect +0.217, 95% CI [" in capsys.readouterr().out


def test_a_regressed_edit_is_reported_and_sets_no_exit_code(tmp_path, monkeypatch, capsys, scripted_sessions):
    """AC-J02-003: a worse edit is a measured result; the run exits 0 when its checks pass."""
    tasks = _catalog(tmp_path / "tasks", ("a", "b", "c"))
    original, edited = _skill(tmp_path / "original", "v1\n"), _skill(tmp_path / "edited", "v2\n")
    out = tmp_path / "runs"
    monkeypatch.setattr(sys, "argv", [
        "dokimi", "agent", "run", "--tasks", str(tasks), "--agent", "claude-code=m", "--reps", "2",
        "--arms", "base,assets", "--helper", f"original={edited}", "--helper", f"edited={original}",
        "--compare", "original=edited", "--out-dir", str(out), "--json"])

    assert _exit_code() == 0
    document = json.loads(capsys.readouterr().out)
    assert document["verdict"] == "pass"
    row, = document["data"]["variants"]
    assert (row["treated"], row["outcome"]) == ("original", "regressed")


@pytest.mark.parametrize(("extra", "message"), [
    (["--compare", "edited=original"], "--compare needs --arms base,assets"),
    (["--arms", "base,assets", "--helper", "edited={skill}", "--compare", "edited=original"],
     "no --helper declares: original"),
])
def test_cli_refuses_a_comparison_it_cannot_run_with_exit_two(tmp_path, monkeypatch, capsys, extra, message):
    from dokimi.agent_run import runner

    tasks = _catalog(tmp_path / "tasks", ("a", "b"))
    skill = _skill(tmp_path / "skill", "v2\n")
    monkeypatch.setattr(runner, "check_controls", lambda *args, **kwargs: pytest.fail("controls ran"))
    out = tmp_path / "runs"
    monkeypatch.setattr(sys, "argv", ["dokimi", "agent", "run", "--tasks", str(tasks), "--agent", "claude-code=m",
                                     "--out-dir", str(out), "--json", *(a.format(skill=skill) for a in extra)])
    with pytest.raises(SystemExit, match="2"):
        cli.main()
    assert not out.exists()
    assert message in json.loads(capsys.readouterr().out)["error"]["message"]


def test_dry_run_lists_the_comparison(tmp_path, monkeypatch, capsys):
    tasks = _catalog(tmp_path / "tasks", ("a",))
    original, edited = _skill(tmp_path / "original", "v1\n"), _skill(tmp_path / "edited", "v2\n")
    monkeypatch.setattr(sys, "argv", [
        "dokimi", "agent", "run", "--tasks", str(tasks), "--agent", "claude-code=m", "--reps", "1",
        "--arms", "base,assets", "--helper", f"original={original}", "--helper", f"edited={edited}",
        "--compare", "edited=original", "--out-dir", str(tmp_path / "runs"), "--dry-run"])
    assert _exit_code() == 0
    assert "Compared on the same cells: edited vs original." in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", [*sys.argv, "--json"])
    assert _exit_code() == 0
    assert json.loads(capsys.readouterr().out)["data"]["compare"] == ["edited=original"]
