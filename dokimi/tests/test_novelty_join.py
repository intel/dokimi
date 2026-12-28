# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""`content novelty join`: a novelty result beside the task effect of the same edit (AC-J02-004).

docs/user-journeys/journeys.md, AC-J02-004: "A novelty result alone is never reported as an improvement in
task outcomes." The conclusion and `improved_in_task_outcomes` read only the task effect.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

from dokimi import cli
from dokimi.agent_run.variants import variant_effects
from dokimi.artifacts import save_artifact, validate_artifact
from dokimi.files import InputError
from dokimi.commands.novelty_budget import save_probe_measure, write_run
from dokimi.novelty.measure import MeasureResult, ProbeRun
from dokimi.novelty.probes import ProbeSet
from dokimi.novelty.report import build_probe_record
from dokimi.novelty.task_join import join, render_markdown

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "artifacts"
NOVELTY = json.loads((FIXTURES / "novelty.v1.json").read_text(encoding="utf-8"))

IMPROVED = {"original": {"a": [50, 50], "b": [40, 60], "c": [70, 70]},
            "edited": {"a": [80, 70], "b": [80, 80], "c": [90, 100]}}
UNCHANGED = {"original": {"a": [50, 50], "b": [50, 50], "c": [50, 50]},
             "edited": {"a": [90, 90], "b": [10, 10], "c": [60, 40]}}
WORSE = {"original": {"a": [90, 90], "b": [80, 90], "c": [70, 70]},
         "edited": {"a": [40, 50], "b": [50, 40], "c": [30, 20]}}


def _sessions(points: dict[str, dict[str, list[int]]], agent: str = "claude-code") -> list[dict]:
    return [{"task": task, "group": "Core", "agent": agent, "model": "m", "arm": arm, "repeat": rep,
             "verdict": "PASS", "claimed": True, "false_success": False, "points": value, "transcript": None}
            for arm, tasks in points.items() for task, values in tasks.items() for rep, value in enumerate(values, 1)]


def _agent_run(*routes: tuple[str, dict], pairs=(("edited", "original"),)) -> dict:
    sessions = [row for agent, points in routes for row in _sessions(points, agent)]
    return {"schema_version": "agent_run.v1", "run_id": "agent-run-1", "mode": "host", "repeats": 2,
            "sessions": sessions, "usage": [], "variants": variant_effects(sessions, pairs, 2)}


def _novelty(added: float, ref: str = "skill:/skills/fit-edited") -> dict:
    artifact = copy.deepcopy(NOVELTY)
    artifact["artifact"]["ref"] = ref
    for scoring in ("lenient", "strict"):
        artifact["paired"][scoring]["added"] = added
    return artifact


def _write(tmp_path: Path, name: str, kind: str, data: dict) -> Path:
    path = tmp_path / name
    save_artifact(kind, data, path)
    return path


def _exit_code() -> int:
    try:
        cli.main()
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else 1
    return 0


@pytest.mark.outcome("cjm-novelty-task-join")
def test_a_novelty_gain_with_no_task_effect_is_not_reported_as_an_improvement(tmp_path, monkeypatch, capsys):
    """AC-J02-004: every atom added, yet the task interval includes 0, so no improvement is reported."""
    after = _write(tmp_path, "after.json", "novelty", _novelty(1.0))
    before = _write(tmp_path, "before.json", "novelty", _novelty(0.2, "skill:/skills/fit"))
    run = _write(tmp_path, "agent-run.json", "agent_run", _agent_run(("claude-code", UNCHANGED)))
    out = tmp_path / "join"
    monkeypatch.setattr(sys, "argv", ["dokimi", "content", "novelty", "join", "--novelty", str(after),
                                     "--reference-novelty", str(before), "--agent-run", str(run),
                                     "--out-dir", str(out)])

    assert _exit_code() == 0, "a null task effect is a measured result (AC-J02-003)"

    report = json.loads((out / "join.json").read_text(encoding="utf-8"))
    validate_artifact("novelty_task_join", report)
    assert report["improved_in_task_outcomes"] is False
    assert report["task_outcome"] == "no_change"
    assert (report["novelty"]["added"], report["reference_novelty"]["added"]) == (1.0, 0.2)
    saved_run_id = json.loads(run.read_text(encoding="utf-8"))["run_id"]
    assert report["task"] == {**report["task"], "agent_run": saved_run_id, "treated": "edited", "reference": "original"}
    printed = capsys.readouterr().out
    assert printed.startswith("No improvement in task outcomes is shown for edited over original: "
                              "the 95% interval of the task effect includes 0.")
    markdown = (out / "join.md").read_text(encoding="utf-8")
    assert "improved" not in markdown.split("## Novelty diagnosis")[0].replace("no_change", "")
    assert "| reference: skill:/skills/fit | answerer-m | 0.200 |" in markdown
    assert "| treated: skill:/skills/fit-edited | answerer-m | 1.000 |" in markdown


def test_only_a_task_interval_above_zero_on_every_route_is_an_improvement():
    improved = join(_novelty(0.0), _agent_run(("claude-code", IMPROVED)))
    assert (improved["task_outcome"], improved["improved_in_task_outcomes"]) == ("improved", True)
    assert improved["conclusion"].startswith("Task outcomes improved: edited scored above original")
    mixed = join(_novelty(1.0), _agent_run(("claude-code", IMPROVED), ("codex", UNCHANGED)))
    assert (mixed["task_outcome"], mixed["improved_in_task_outcomes"]) == ("no_change", False)


@pytest.mark.parametrize(("routes", "expected"), [
    ((("claude-code", IMPROVED), ("codex", WORSE)), "regressed"),
    ((("claude-code", IMPROVED), ("codex", {"original": {"a": [50, 50]}, "edited": {"a": [90, 90]}})),
     "inconclusive"),
    ((("claude-code", WORSE), ("codex", {"original": {"a": [50, 50]}, "edited": {"a": [90, 90]}})), "regressed"),
    ((("claude-code", UNCHANGED),), "no_change"),
])
def test_a_regression_outweighs_an_unread_route_which_outweighs_no_change(routes, expected):
    report = join(_novelty(1.0), _agent_run(*routes))
    assert report["task_outcome"] == expected
    assert report["improved_in_task_outcomes"] is False


def test_the_pair_is_chosen_when_the_run_compared_several():
    pairs = (("edited", "original"), ("original", "edited"))
    run = _agent_run(("claude-code", IMPROVED), pairs=pairs)
    with pytest.raises(InputError, match="more than one pair; choose one with --compare: edited=original, "
                                         "original=edited"):
        join(_novelty(1.0), run)
    assert join(_novelty(1.0), run, ("original", "edited"))["task_outcome"] == "regressed"
    with pytest.raises(InputError, match="has no --compare edited=base"):
        join(_novelty(1.0), run, ("edited", "base"))


def test_a_run_without_compare_is_refused():
    run = {**_agent_run(("claude-code", IMPROVED)), "variants": []}
    with pytest.raises(InputError, match="rerun `agent run` with --compare EDITED=ORIGINAL"):
        join(_novelty(1.0), run)
    del run["variants"]
    with pytest.raises(InputError, match="has no variants"):
        join(_novelty(1.0), run)


@pytest.mark.parametrize("paired", [None, {}, {"lenient": None}])
def test_a_novelty_file_without_a_paired_result_is_refused(paired):
    novelty = _novelty(1.0)
    if paired is None:
        del novelty["paired"]
    else:
        novelty["paired"] = paired
    with pytest.raises(InputError, match="has no paired lenient result"):
        join(novelty, _agent_run(("claude-code", IMPROVED)))



def test_json_prints_the_report_under_data_and_the_summary_on_stderr(tmp_path, monkeypatch, capsys):
    novelty = _write(tmp_path, "novelty.json", "novelty", _novelty(1.0))
    run = _write(tmp_path, "agent-run.json", "agent_run", _agent_run(("claude-code", IMPROVED)))
    monkeypatch.setattr(sys, "argv", ["dokimi", "content", "novelty", "join", "--novelty", str(novelty),
                                     "--agent-run", str(run), "--json"])
    assert _exit_code() == 0
    captured = capsys.readouterr()
    document = json.loads(captured.out)
    assert document["data"]["improved_in_task_outcomes"] is True
    validate_artifact("novelty_task_join", document["data"])  # stamped without --out-dir too
    assert document["data"]["schema_version"] == "novelty_task_join.v1"
    assert captured.err.startswith("Task outcomes improved")


def test_json_prints_what_out_dir_saves(tmp_path, monkeypatch, capsys):
    """`join --json` help, "the joined report under data": the same document join.json holds."""
    novelty = _write(tmp_path, "novelty.json", "novelty", _novelty(1.0))
    run = _write(tmp_path, "agent-run.json", "agent_run", _agent_run(("claude-code", IMPROVED)))
    assert _join_cli(monkeypatch, novelty, run, "--json", "--out-dir", str(tmp_path / "join")) == 0
    saved = json.loads((tmp_path / "join" / "join.json").read_text(encoding="utf-8"))
    assert json.loads(capsys.readouterr().out)["data"] == saved


def test_the_markdown_puts_the_task_effect_before_the_novelty_diagnosis():
    markdown = render_markdown(join(_novelty(0.5), _agent_run(("claude-code", IMPROVED))))
    assert markdown.index("## Task effect (decides the conclusion)") < markdown.index("## Novelty diagnosis")
    assert "| claude-code | m | +0.267 | [+" in markdown
    assert "reference:" not in markdown, "no reference row without --reference-novelty"


def _probe_record(ref: str = "skill:/skills/fit-edited") -> dict:
    """What `content novelty probe` writes: two atoms the skill added, one it already knew."""
    runs = [ProbeRun(atom_id=atom, probe_kind="direct", arm=arm, question="q", response="r", verdict=verdict)
            for atom, before, after in (("a1", "wrong_other", "correct_complete"),
                                        ("a2", "wrong_other", "correct_complete"),
                                        ("a3", "correct_complete", "correct_complete"))
            for arm, verdict in (("no_artifact", before), ("full", after))]
    return build_probe_record(artifact_ref=ref, model="answerer-m", judge_model="judge-j", probed_bundle=None,
                              atoms_bundle=None, probe_set=ProbeSet(probes=[]),
                              measure_result=MeasureResult(runs=runs, arms=("no_artifact", "full")))


def _join_cli(monkeypatch, novelty: Path, run: Path, *extra: str) -> int:
    monkeypatch.setattr(sys, "argv", ["dokimi", "content", "novelty", "join", "--novelty", str(novelty),
                                     "--agent-run", str(run), *extra])
    return _exit_code()


def test_the_output_of_probe_is_joined_as_the_walkthrough_says(tmp_path, monkeypatch):
    """docs/skill-novelty-walkthrough.md, "Join the novelty result to the task effect": `probes.json` of `probe`."""
    finished = MeasureResult()  # nothing left unrun or ungraded: the record is written at --out
    after = save_probe_measure(_probe_record(), tmp_path / "after" / "probes.json", finished)
    before = save_probe_measure(_probe_record("skill:/skills/fit"), tmp_path / "before" / "probes.json", finished)
    run = _write(tmp_path, "agent-run.json", "agent_run", _agent_run(("claude-code", UNCHANGED)))
    out = tmp_path / "join"
    assert _join_cli(monkeypatch, after, run, "--reference-novelty", str(before), "--out-dir", str(out)) == 0

    report = json.loads((out / "join.json").read_text(encoding="utf-8"))
    validate_artifact("novelty_task_join", report)
    assert report["novelty"] == {"ref": "skill:/skills/fit-edited", "ref_digest": None, "model": "answerer-m",
                                 "judge_model": "judge-j", "run_id": None, "added": pytest.approx(2 / 3, abs=1e-4),
                                 "ci95_added": report["novelty"]["ci95_added"], "n_paired": 3}
    assert report["reference_novelty"]["ref"] == "skill:/skills/fit"
    assert report["improved_in_task_outcomes"] is False


def test_a_partial_probe_result_is_refused_with_exit_two(tmp_path, monkeypatch):
    partial = write_run(_probe_record(), tmp_path / "probes.json",
                        {"reason": "spend_cap", "calls_done": 2, "calls_planned": 6, "message": "stopped"})
    run = _write(tmp_path, "agent-run.json", "agent_run", _agent_run(("claude-code", IMPROVED)))
    assert _join_cli(monkeypatch, partial, run, "--out-dir", str(tmp_path / "join")) == 2
    assert not (tmp_path / "join" / "join.json").exists()


@pytest.mark.parametrize(("change", "named"), [
    (lambda r: r.update(artifact=""), "names no artifact"),
    (lambda r: r.update(paired=[]), "no paired lenient result"),
    (lambda r: r.update(model=None), "model of the wrong type"),
    (lambda r: r.update(judge_model=7), "judge_model of the wrong type"),
    (lambda r: r.update(ref_digest=["d"]), "ref_digest of the wrong type"),
    (lambda r: r.update(run_id=1), "run_id of the wrong type"),
    (lambda r: r["paired"]["lenient"].update(added="0.5"), "added of the wrong type"),
    (lambda r: r["paired"]["lenient"].update(added=True), "added of the wrong type"),
    (lambda r: r["paired"]["lenient"].update(added=float("nan")), "added of the wrong type"),
    (lambda r: r["paired"]["lenient"].update(added=1.5), "added of the wrong type"),
    (lambda r: r["paired"]["lenient"].update(ci95_added=[0.1]), "ci95_added of the wrong type"),
    (lambda r: r["paired"]["lenient"].update(ci95_added=[0.1, "x"]), "ci95_added of the wrong type"),
    (lambda r: r["paired"]["lenient"].update(n_paired=-1), "n_paired of the wrong type"),
    (lambda r: r["paired"]["lenient"].update(n_paired=2.5), "n_paired of the wrong type"),
])
def test_a_probe_record_with_a_field_of_the_wrong_shape_is_refused(change, named):
    """A probe record has no schema: the fields the join reads are checked (schemas/novelty_task_join.v1.json)."""
    record = _probe_record()
    change(record)
    with pytest.raises(InputError, match=named):
        join(record, _agent_run(("claude-code", IMPROVED)))


def test_a_novelty_file_with_no_paired_probe_is_refused(tmp_path, monkeypatch, capsys):
    """`n_paired` 0 (every probe of one arm errored) leaves `added` at 0.0 with nothing measured: exit 2, not 0.000."""
    for record in (_novelty(0.0), _probe_record()):  # analyze's novelty.v1 and probe's record
        record["paired"]["lenient"].update(n_paired=0, ci95_added=None)
        with pytest.raises(InputError, match="has no paired probe"):
            join(record, _agent_run(("claude-code", IMPROVED)))
    novelty = _novelty(0.0)
    novelty["paired"]["lenient"].update(n_paired=0, ci95_added=None)
    run = _write(tmp_path, "agent-run.json", "agent_run", _agent_run(("claude-code", IMPROVED)))
    assert _join_cli(monkeypatch, _write(tmp_path, "novelty.json", "novelty", novelty), run) == 2
    assert "no paired probe" in capsys.readouterr().err


def test_an_analyze_file_is_still_checked_against_its_schema(tmp_path, monkeypatch, capsys):
    novelty = _novelty(1.0)
    novelty["artifact"] = "skill:/skills/fit-edited"  # the probe shape, but with schema_version: not a probe record
    path = tmp_path / "novelty.json"
    path.write_text(json.dumps(novelty), encoding="utf-8")
    run = _write(tmp_path, "agent-run.json", "agent_run", _agent_run(("claude-code", IMPROVED)))
    assert _join_cli(monkeypatch, path, run) == 2
    assert "is not a valid novelty artifact" in capsys.readouterr().err


@pytest.mark.parametrize("bad", ["missing", "empty", "partial", "stopped", "not-an-object"])
def test_cli_refuses_an_unusable_agent_run_with_exit_two(tmp_path, monkeypatch, capsys, bad):
    novelty = _write(tmp_path, "novelty.json", "novelty", _novelty(1.0))
    run = tmp_path / "agent-run.json"
    if bad == "empty":
        run.write_text("", encoding="utf-8")
    elif bad in ("partial", "stopped"):  # a cap stop writes no variants (agent_run.v1 `partial`); `partial` keeps them
        stopped = {**_agent_run(("claude-code", IMPROVED)), "partial": {"reason": "call_cap", "message": "stopped"}}
        if bad == "stopped":
            del stopped["variants"]
        run.write_text(json.dumps(stopped), encoding="utf-8")
    elif bad == "not-an-object":
        run.write_text("[]", encoding="utf-8")
    out = tmp_path / "join"
    monkeypatch.setattr(sys, "argv", ["dokimi", "content", "novelty", "join", "--novelty", str(novelty),
                                     "--agent-run", str(run), "--out-dir", str(out)])
    assert _exit_code() == 2
    assert not (out / "join.json").exists()
    if bad in ("partial", "stopped"):  # told the run was stopped, not to rerun with --compare
        err = capsys.readouterr().err
        assert "stopped the run before it finished" in err and "--compare" not in err


def test_cli_refuses_an_out_dir_that_is_a_file_before_reading_inputs(tmp_path, monkeypatch):
    out = tmp_path / "join"
    out.write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["dokimi", "content", "novelty", "join", "--novelty", str(tmp_path / "none"),
                                     "--agent-run", str(tmp_path / "none"), "--out-dir", str(out)])
    assert _exit_code() == 2


@pytest.mark.parametrize("value", ["edited", "=original", "edited="])
def test_cli_refuses_a_malformed_compare_pair(monkeypatch, value):
    monkeypatch.setattr(sys, "argv", ["dokimi", "content", "novelty", "join", "--novelty", "n.json",
                                     "--agent-run", "r.json", "--compare", value])
    assert _exit_code() == 2
