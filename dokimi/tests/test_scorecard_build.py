# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
from dataclasses import replace

import pytest

from dokimi.agent_run.helpers import Helper, helper_effects
from dokimi.artifacts import load_artifact, save_artifact
from dokimi.eval_coverage import Mapping, coverage_report


def _coverage(graph, mappings):
    return coverage_report(graph, mappings, "fixtures", map_info={"file": "coverage-map.json", "entries": len(mappings), "graph_digest": "0" * 64},
                           mapper={"model": "m", "prompt_version": "p", "draws": 1, "mapped": 0, "reused": 0, "user_confirmed": 0, "stale_confirmations": 0, "removed_entries": 0, "unknown_nodes": 0, "mean_agreement": None, "split_evals": [], "noise": None})
from dokimi.scorecard.build import Evidence, Inputs, build, markdown
from dokimi.scorecard.choice import report


def _ready(choice):
    release = Evidence({"actions": {str(i): "PASS" for i in range(1, 5)}}, "release.json")
    graph = {"artifact_name": "Example", "nodes": [{"id": "n1", "path_class": "core", "text": "Fit"}]}
    coverage = _coverage(graph, [Mapping("fit", "task", ("n1",))])
    coverage["controls"] = {"source_mix": {"real": 1}, "mostly_synthetic": False}
    sessions = [{"task": "fit", "group": "Core", "agent": "codex", "model": "m", "arm": "base", "repeat": i,
                 "verdict": "PASS", "points": 90, "claimed": True} for i in range(1, 4)]
    helpers = {"status": "PASS", "comparisons": [{"effect": 0, "helper": "docs", "agent": "codex"}]}
    return Inputs("Example", "Linux wheel", release=release, coverage=Evidence(coverage, "coverage.json"),
                  agents=Evidence({"sessions": sessions, "repeats": 3, "helpers": helpers, "mode": "host"}, "agents.json"),
                  choice=choice)


def _search(rank):
    url = "https://www.intel.com/docs"
    row = {"id": "1", "question": "fit", "component": None, "mode": "web", "status": "COMPLETE", "checks": {
        "recall": True, "rank": rank, "current": True, "no_retired": True}, "page": url, "search_results": [url],
        "citations": [url], "competitors": []}
    scan = report("Example", [row], 1, {"freshness": {"Context7": {"updated": "2026-06-30"}, "DeepWiki": {"updated": "2026-06-30"}}})
    return {**scan, "owner_sources": ["https://intel.com"]}


@pytest.mark.parametrize("rank, expected", [(True, "GREEN"), (False, "YELLOW")])
def test_release_flag_and_level_are_built_from_recorded_gates(tmp_path, rank, expected):
    data = build(_ready(Evidence(_search(rank), "choice.json")))
    assert data["release"] == expected
    assert data["level"] == (5 if rank else 3)
    assert len(data["actions"]) == 12
    assert {row["status"] for row in data["actions"][:7]} == {"PASS"}
    assert "[Evidence](choice.json)" in markdown(data)
    path = tmp_path / "scorecard.json"
    save_artifact("ai_ready_scorecard", data, path)
    assert load_artifact("ai_ready_scorecard", path)["badge"] == data["badge"]


def test_release_failure_wins_over_choice_and_inconclusive_preserves_open():
    ready = _ready(Evidence(_search(True), "choice.json"))
    ready.release.data["actions"]["1"] = "FAIL"
    invalid = build(ready)
    assert invalid["release"] == "RED" and invalid["level"] == 0
    assert invalid["fixes"][0]["action"] == 1
    ready.release.data["actions"]["1"] = "INCONCLUSIVE"
    incomplete = build(ready)
    assert incomplete["release"] == "OPEN"
    assert incomplete["actions"][0]["status"] == "OPEN"


@pytest.mark.parametrize(("record", "target"), [
    (r"C:\runs\coverage (final)#1.json", "file:///C:/runs/coverage%20%28final%29%231.json"),
    (r"\\host\share\coverage.json", "file://host/share/coverage.json"),
    (r"\\?\C:\runs\coverage.json", "file:///C:/runs/coverage.json"),
    (r"\\?\UNC\host\share\coverage.json", "file://host/share/coverage.json"),
    ("/runs/coverage file.json", "file:///runs/coverage%20file.json"),
    ("pilot/coverage file.json", "pilot/coverage%20file.json"),
])
def test_markdown_links_to_evidence_records(record, target):
    ready = _ready(Evidence(_search(True), "choice.json"))
    card = build(replace(ready, coverage=replace(ready.coverage, record=record)))

    assert card["actions"][4]["record"] == record
    assert f"[Evidence]({target})" in markdown(card)


@pytest.mark.parametrize(("previous_date", "previous_rank", "previous_product", "expected"), [
    ("2026-12-31", True, "Example", "PASS"),
    ("2026-12-31", False, "Example", "FAIL"),
    ("2026-09-30", True, "Example", "OPEN"),
    ("2026-12-31", True, "Other", "OPEN"),
])
def test_topical_authority_needs_the_same_product_in_the_previous_quarter(previous_date, previous_rank,
                                                                       previous_product, expected):
    current = {**_search(True), "observed_at": "2027-01-01T00:00:00Z"}
    previous = {**_search(previous_rank), "observed_at": previous_date + "T00:00:00Z", "product": previous_product}
    ready = _ready(Evidence(current, "choice.json"))
    result = build(replace(ready, past=(Evidence(previous, "previous.json"),)))
    assert result["actions"][11]["status"] == expected
    assert result["level"] == (6 if expected == "PASS" else 5)
    assert result["release"] == "GREEN"


def test_scorecard_without_evidence_reports_twelve_unchecked_actions(tmp_path, capsys):
    from dokimi.cli import parse_args

    out = tmp_path / "empty"
    args = parse_args(["scorecard", "build", "Example", "--profile", "wheel", "--out-dir", str(out), "--json"])
    args.func(args)
    card = json.loads(capsys.readouterr().out)["data"]
    assert card["level"] == 0 and card["release"] == "OPEN"
    assert {row["status"] for row in card["actions"]} == {"NOT RUN"}
    assert (out / "scorecard.md").read_text(encoding="utf-8").count("| NOT RUN |") == 12


def test_component_card_scopes_agent_scores_and_helper_effects():
    ready = _ready(Evidence(_search(True), "choice.json"))
    sessions = ready.agents.data["sessions"]
    for row in sessions:
        row["component"] = "fit"
    sessions.extend([{**row, "arm": "docs", "points": 95} for row in sessions])
    sessions.extend([{**row, "task": "serve", "component": "serve", "points": 30} for row in sessions])

    fit = build(replace(ready, component="fit"))
    serve = build(replace(ready, component="serve"))
    assert fit["usage"][0]["usage"] == 9
    assert fit["actions"][6]["status"] == "PASS"
    assert serve["usage"][0]["usage"] == 3
    assert serve["release"] == "RED"


def test_saved_pilot_build_is_offline_and_links_the_replayed_records(tmp_path, capsys):
    from dokimi.cli import parse_args

    archive = tmp_path / "archive"
    r2 = archive / "axpilot" / "r2"
    r2.mkdir(parents=True)
    (r2 / "tasks.json").write_text('{"skx-fit":{"group":"Core"}}', encoding="utf-8")
    passed = {"task": "skx-fit", "agent": "claude", "arm": "base", "pts": 90, "ok_c": True, "ok_i": True, "claimed": True,
              "wall": 1, "cost": 0.01, "tok": 20}
    (r2 / "scored2.json").write_text(json.dumps([{**passed, "run": f"run{i}"} for i in range(1, 4)]), encoding="utf-8")
    (archive / "pilot-sklearnex-dokimi-2026-11.md").write_text(
        "## A1 — scikit-learn-intelex\n| **All** | 10 | 7 (70%) | 2 (20%) | 6 (60%) | 9 (90%) |\n"
        "| sklearnex 1.0 | Install | **FAIL** | The documented import fails. |\n"
        "sklearnex **81%** weighted and 28/28 behave as intended\n",
        encoding="utf-8",
    )
    out = tmp_path / "result"
    args = parse_args(["scorecard", "build", "--pilot", str(archive), "--profile", "sklearnex",
                       "--out-dir", str(out), "--json"])
    args.func(args)
    evidence = json.loads(capsys.readouterr().out)
    card = evidence["data"]
    assert evidence["cost"]["calls"] == 0
    assert card["release"] == "RED" and card["choice"] == pytest.approx(6.1)
    assert "Usage: Claude Code 10.0" in card["badge"]
    assert [row["status"] for row in card["actions"][:6]] == ["FAIL", "NOT RUN", "NOT RUN", "NOT RUN", "PASS", "PASS"]
    assert load_artifact("agent_run", out / "agent-run.json")["pilot_usage"][0]["usage"] == 10.0
    assert load_artifact("choice_scan", out / "choice-scan.json")["scores"]["web"]["status"] == "NOT RUN"
    scan_row = card["actions"][7]
    assert (scan_row["status"], scan_row["record"]) == ("NOT RUN", "choice-scan.json")
    assert scan_row["measurement"] == "Web scan not run; training-only scan: Choice 6.1, 10/10 answers"


def test_unmeasured_false_success_rate_keeps_action_six_open():
    ready = _ready(Evidence(_search(True), "choice.json"))
    for session in ready.agents.data["sessions"]:
        session["claimed"] = False

    card = build(ready)

    assert card["usage"][0]["usage"] == 9
    assert card["usage"][0]["false_success_rate"] is None
    assert card["actions"][5]["status"] == "OPEN"
    assert card["release"] == "OPEN"


def test_recorded_scorecard_keeps_choice_observation_time():
    scan = {**_search(True), "observed_at": "2026-09-30T12:00:00Z"}

    card = build(_ready(Evidence(scan, "q3.json")))

    assert card["observed_at"] == scan["observed_at"]


def _cli_card(tmp_path, monkeypatch, *options, profile="wheel"):
    from dokimi import cli

    out = tmp_path / "output"
    monkeypatch.setattr("sys.argv", ["dokimi", "scorecard", "build", "Example", "--profile", profile,
                                   "--out-dir", str(out), *options])
    cli.main()
    return out


@pytest.mark.parametrize(("kind", "flag", "field", "message"), [
    ("release_check", "--release", "product", "product does not match the evidence"),
    ("release_check", "--release", "profile", "profile does not match the release evidence"),
    ("choice_scan", "--choice", "product", "product does not match the evidence"),
])
def test_recorded_scorecard_rejects_mismatched_release_or_choice(tmp_path, monkeypatch, capsys,
                                                                kind, flag, field, message):
    data = _search(True) if kind == "choice_scan" else {
        "product": "Example", "profile": "wheel", "actions": {str(n): "PASS" for n in range(1, 5)},
        "items": [{"action": n, "item": "done", "status": "PASS"} for n in range(1, 5)],
    }
    data[field] = "different"
    evidence = tmp_path / "evidence.json"
    save_artifact(kind, data, evidence)

    with pytest.raises(SystemExit) as error:
        _cli_card(tmp_path, monkeypatch, flag, str(evidence))

    assert error.value.code == 2
    assert message in capsys.readouterr().err
    assert not (tmp_path / "output").exists()


@pytest.mark.parametrize("plan", [None, "not a plan", 42])
def test_missing_or_malformed_content_plan_keeps_action_eleven_open(plan):
    scan = {**_search(False), "content_plans": {"fit": plan}}

    card = build(_ready(Evidence(scan, "choice.json")))

    assert card["actions"][10]["status"] == "OPEN"


def _replayed_agents(tmp_path, profile="sklearnex"):
    sessions = _ready(Evidence()).agents.data["sessions"]
    for session in sessions:
        session.update(component="fit", points=None, false_success=False, transcript=None)
    path = tmp_path / "agents.json"
    save_artifact("agent_run", {"mode": "replay", "profile": profile, "repeats": 3, "sessions": sessions, "usage": []}, path)
    return path


def test_recorded_scorecard_rejects_mismatched_agent_profile(tmp_path, monkeypatch, capsys):
    agents = _replayed_agents(tmp_path)

    with pytest.raises(SystemExit) as error:
        _cli_card(tmp_path, monkeypatch, "--agents", str(agents), profile="toolkit-manager")

    assert error.value.code == 2
    assert "profile does not match the agent evidence" in capsys.readouterr().err
    assert not (tmp_path / "output").exists()


def test_recorded_scorecard_rejects_unknown_component(tmp_path, monkeypatch, capsys):
    agents = _replayed_agents(tmp_path)

    with pytest.raises(SystemExit) as error:
        _cli_card(tmp_path, monkeypatch, "--agents", str(agents), "--component", "typo", profile="sklearnex")

    assert error.value.code == 2
    assert "component 'typo' not found" in capsys.readouterr().err
    assert not (tmp_path / "output").exists()


@pytest.mark.parametrize("source", ["agents", "choice"])
def test_recorded_scorecard_accepts_component_from_either_evidence_source(tmp_path, monkeypatch, source):
    if source == "agents":
        path = _replayed_agents(tmp_path, profile="wheel")
    else:
        data = _search(True)
        data["components"] = {"fit": data["scores"]}
        path = tmp_path / "choice.json"
        save_artifact("choice_scan", data, path)

    out = _cli_card(tmp_path, monkeypatch, f"--{source}", str(path), "--component", "fit")

    assert load_artifact("ai_ready_scorecard", out / "scorecard.json")["component"] == "fit"


def test_recorded_replay_badge_uses_measured_usage(tmp_path, monkeypatch):
    agents = _replayed_agents(tmp_path)

    out = _cli_card(tmp_path, monkeypatch, "--agents", str(agents), "--component", "fit", profile="sklearnex")
    card = load_artifact("ai_ready_scorecard", out / "scorecard.json")

    assert card["actions"][5]["status"] == "OPEN"
    assert card["usage"][0]["usage"] is None
    assert "pilot_usage" not in card["usage"][0]
    assert "Usage: Codex INCONCLUSIVE" in card["badge"]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf"), None])
def test_invalid_choice_cannot_greenlight_release_or_pass_authority(value):
    scan = _search(True)
    scan["scores"]["web"]["choice"] = value
    previous = {**_search(True), "observed_at": "2026-09-30T12:00:00Z"}
    scan["observed_at"] = "2026-10-01T12:00:00Z"
    ready = _ready(Evidence(scan, "choice.json"))

    card = build(replace(ready, past=(Evidence(previous, "q3.json"),)))

    assert card["release"] == "YELLOW"
    assert card["choice"] is None
    assert card["actions"][11]["status"] == "OPEN"


@pytest.mark.parametrize(("status", "action"), [("INCONCLUSIVE", "OPEN"), ("NOT RUN", "NOT RUN")])
def test_incomplete_modes_do_not_contribute_choice(tmp_path, status, action):
    scan = _search(True)
    scan["scores"]["web"]["status"] = status
    scan["scores"]["training"].update(status=status, choice=10)
    path = tmp_path / "choice.json"
    save_artifact("choice_scan", scan, path)

    card = build(_ready(Evidence(load_artifact("choice_scan", path), str(path))))

    assert card["release"] == "YELLOW"
    assert card["choice"] is None
    assert card["choice_modes"] == {"training": None, "web": None}
    assert card["actions"][7]["status"] == action


def _training(answered, unanswered=0, *, component=None, status="INCONCLUSIVE"):
    rank = [True] + [False] * (answered - 1)  # Choice 10 for the first answer, 8 for each other one
    rows = [{"id": f"t{i}", "question": "fit", "component": component, "mode": "training", "status": "COMPLETE",
             "checks": {"recall": True, "rank": first, "current": True, "no_retired": True}}
            for i, first in enumerate(rank[:answered])]
    rows += [{"id": f"u{i}", "question": "fit", "component": component, "mode": "training", "status": status}
             for i in range(unanswered)]
    return report("Example", rows, 1, {})


def _action_eight(card):
    [line] = [line for line in markdown(card).splitlines() if line.startswith("| 8. ")]
    return card["actions"][7], line


@pytest.mark.parametrize(("answered", "unanswered", "said"), [
    (3, 1, "Choice 8.7, 3/4 answers"),
    (1, 2, "no Choice value, 1/3 answers"),
    (0, 2, "no Choice value, 0/2 answers"),
])
def test_training_only_scan_shows_on_action_eight(tmp_path, answered, unanswered, said):
    path = tmp_path / "choice.json"
    save_artifact("choice_scan", _training(answered, unanswered), path)

    card = build(_ready(Evidence(load_artifact("choice_scan", path), "choice.json")))
    row, line = _action_eight(card)

    measurement = f"Web scan not run; training-only scan: {said}"
    assert (row["status"], row["measurement"], row["record"]) == ("NOT RUN", measurement, "choice.json")
    assert line == f"| 8. Watch the visibility scans | {measurement} | NOT RUN | [Evidence](choice.json) |"
    assert card["choice"] is None and card["badge"].endswith("Choice NOT RUN")
    assert {other["measurement"] for other in card["actions"][8:]} == {"No evidence supplied"}


def test_training_score_without_a_value_is_not_given_one():
    scan = _training(3)
    scan["scores"]["training"]["choice"] = None

    row, _ = _action_eight(build(_ready(Evidence(scan, "choice.json"))))

    assert row["measurement"] == "Web scan not run; training-only scan: no Choice value, 3/3 answers"


def test_training_only_scan_shows_on_the_cards_of_the_components_it_covers():
    ready = _ready(Evidence(_training(3, component="fit"), "choice.json"))

    covered, _ = _action_eight(build(replace(ready, component="fit")))
    other, _ = _action_eight(build(replace(ready, component="serve")))

    assert covered["measurement"] == "Web scan not run; training-only scan: Choice 8.7, 3/3 answers"
    assert covered["record"] == "choice.json"
    assert (other["measurement"], other["record"]) == ("No evidence supplied", None)


@pytest.mark.parametrize("counts", [{}, {"answers": 3}, {"planned": 3}])
def test_component_score_without_both_counts_leaves_them_out(counts):
    scan = {**_training(3), "components": {"fit": {"training": {"status": "COMPLETE", "choice": 5.2, **counts}}}}

    row, _ = _action_eight(build(replace(_ready(Evidence(scan, "choice.json")), component="fit")))

    assert row["measurement"] == "Web scan not run; training-only scan: Choice 5.2"


def test_scan_with_neither_mode_run_supplies_no_action_eight_evidence():
    row, _ = _action_eight(build(_ready(Evidence(_training(0, 2, status="NOT RUN"), "choice.json"))))

    assert (row["status"], row["measurement"], row["record"]) == ("NOT RUN", "No evidence supplied", None)


@pytest.mark.parametrize(("web_status", "status", "measurement"), [
    ("COMPLETE", "PASS", "1/1 web answers"),
    ("INCONCLUSIVE", "OPEN", "Web scan evidence is incomplete"),
])
def test_web_scan_keeps_action_eight_when_training_ran_too(web_status, status, measurement):
    scan = _search(True)
    scan["scores"]["training"] = _training(3)["scores"]["training"]
    scan["scores"]["web"]["status"] = web_status

    row, _ = _action_eight(build(_ready(Evidence(scan, "choice.json"))))

    assert (row["status"], row["measurement"]) == (status, measurement)


def test_blocking_finding_on_an_unrun_action_eight_keeps_the_scan_record():
    finding = {"id": "F-1", "type": "content", "severity": "blocker", "status": "new", "action": 8, "symptom": "Unseen"}
    findings = Evidence({"product": "Example", "profile": "Linux wheel", "findings": [finding]}, "findings.json")
    ready = replace(_ready(Evidence(_training(3), "choice.json")), findings=findings)

    row, line = _action_eight(build(ready))

    assert (row["status"], row["measurement"], row["record"]) == ("FAIL", "Unseen", "choice.json")
    assert line.endswith("| [Evidence](choice.json) · [F-1](findings.md#F-1) |")


_POINTS = {("base", "PASS"): 88, ("base", "FAIL"): 30}  # any other arm scores one point more than the base


def _arm(arm, verdicts, agent="codex", model="m", component="fit"):
    """One session per letter: P passes, F fails, U is unscored; three repeats to a task."""
    named = {"P": "PASS", "F": "FAIL", "U": "INCONCLUSIVE"}
    return [{"task": f"{component}{i // 3}", "group": "Core", "agent": agent, "model": model, "arm": arm,
             "repeat": i % 3 + 1, "verdict": named[letter], "claimed": True, "false_success": False, "transcript": None,
             "points": None if letter == "U" else _POINTS.get((arm, named[letter]), _POINTS["base", named[letter]] + 1),
             "component": component}
            for i, letter in enumerate(verdicts)]


def _helper_card(tmp_path, sessions, *names, component=None):
    helpers = helper_effects(sessions, tuple(Helper(name, tmp_path) for name in names), 3)
    path = tmp_path / "agents.json"
    save_artifact("agent_run", {"mode": "host", "repeats": 3, "sessions": sessions, "usage": [], "helpers": helpers}, path)
    agents = Evidence(load_artifact("agent_run", path), "agents.json")
    return build(replace(_ready(Evidence()), agents=agents, component=component))


@pytest.mark.parametrize(("base", "helped", "status", "said"), [
    ("PPPPPP", "PPPPPP", "PASS", "+0.10 (8.80 to 8.90; 6/6 and 6/6 sessions pass)"),
    ("FFFFFF", "FFFFFF", "PASS", "+0.10 (3.00 to 3.10; 0/6 and 0/6 sessions pass)"),
    ("PPPPPPFFF", "PPPPPPPPP", "PASS", "+2.03 (6.87 to 8.90; 6/9 and 9/9 sessions pass)"),
    ("PPPPPPPPF", "PPPPPPPPU", "PASS", "+0.10 (8.80 to 8.90; 8/8 and 8/8 sessions pass, 1 of 9 pairs not scored)"),
    ("PPPPPPPPP", "PPPPPUUUU", "OPEN", "inconclusive (5/5 and 5/5 sessions pass, 4 of 9 pairs not scored)"),
    ("UUUPPPPPP", "PPPPPPUUU", "OPEN", "inconclusive (3/3 and 3/3 sessions pass, 6 of 9 pairs not scored)"),
])
def test_helper_row_shows_both_usage_figures_and_the_scored_pairs(tmp_path, base, helped, status, said):
    card = _helper_card(tmp_path, _arm("base", base) + _arm("docs", helped), "docs")

    row = card["actions"][6]
    assert (row["status"], row["measurement"]) == (status, f"docs on Codex {said}")
    assert f"| {row['measurement']} | {status} | [Evidence](agents.json) |" in markdown(card)


def test_helper_row_counts_each_helper_agent_and_model_on_its_own(tmp_path):
    sessions = []
    for agent, model, base, docs, index in [("claude-code", "m", "PPP", "PPF", "PPP"),
                                            ("codex", "a", "FPP", "FPP", "FFP"), ("codex", "b", "FFF", "FFF", "FFF")]:
        for arm, verdicts in (("base", base), ("docs", docs), ("index", index)):
            sessions += _arm(arm, verdicts, agent=agent, model=model)

    measurement = _helper_card(tmp_path, sessions, "docs", "index")["actions"][6]["measurement"]

    assert [part.split(" (")[0].rsplit(" ", 1)[0] for part in measurement.split("); ")] == [
        "docs on Claude Code", "docs on Codex", "docs on Codex",
        "index on Claude Code", "index on Codex", "index on Codex"]
    assert [part.split("; ")[-1].rstrip(")") for part in measurement.split("); ")] == [
        "3/3 and 2/3 sessions pass", "2/3 and 2/3 sessions pass", "0/3 and 0/3 sessions pass",
        "3/3 and 3/3 sessions pass", "2/3 and 1/3 sessions pass", "0/3 and 0/3 sessions pass"]


def test_component_card_counts_the_passes_of_its_own_sessions(tmp_path):
    sessions = [row for component, verdicts in (("fit", "PPPPPP"), ("serve", "FFF"))
                for arm in ("base", "docs") for row in _arm(arm, verdicts, component=component)]

    said = {component: _helper_card(tmp_path, sessions, "docs", component=component)["actions"][6]["measurement"]
            for component in ("fit", "serve")}

    assert said == {"fit": "docs on Codex +0.10 (8.80 to 8.90; 6/6 and 6/6 sessions pass)",
                    "serve": "docs on Codex +0.10 (3.00 to 3.10; 0/3 and 0/3 sessions pass)"}


def test_agent_without_a_helper_session_gets_no_pass_counts(tmp_path):
    sessions = _arm("base", "PPP") + _arm("docs", "PPP") + _arm("base", "PPP", agent="claude-code")

    measurement = _helper_card(tmp_path, sessions, "docs")["actions"][6]["measurement"]

    assert measurement == ("docs on Claude Code inconclusive; "
                           "docs on Codex +0.10 (8.80 to 8.90; 3/3 and 3/3 sessions pass)")


@pytest.mark.parametrize(("extra", "said"), [
    ({}, ""),
    ({"base_usage": 9.0}, ""),
    ({"helper_usage": 9.0}, ""),
    ({"base_usage": 9.0, "helper_usage": 9.0, "model": "m"}, " (9.00 to 9.00)"),
])
def test_hand_written_comparison_shows_only_what_it_holds(extra, said):
    ready = _ready(Evidence())
    ready.agents.data["helpers"]["comparisons"][0].update(extra)

    assert build(ready)["actions"][6]["measurement"] == f"docs on Codex +0.00{said}"


def test_comparison_of_a_model_with_no_base_session_gets_no_pass_counts():
    ready = _ready(Evidence())
    ready.agents.data["sessions"] += [{**row, "arm": "docs", "model": "other"} for row in ready.agents.data["sessions"]]
    ready.agents.data["helpers"]["comparisons"][0]["model"] = "other"

    assert build(ready)["actions"][6]["measurement"] == "docs on Codex +0.00"


def test_missing_helper_reason_stands_alone(tmp_path):
    row = _helper_card(tmp_path, _arm("base", "PPP"))["actions"][6]

    assert (row["status"], row["measurement"]) == ("FAIL", "no shipping helper declared")


@pytest.mark.parametrize(("product", "owner_sources", "citations", "expected"), [
    ("NVIDIA NIM", ["https://nvidia.com"], ["https://docs.nvidia.com/nim"], "PASS"),
    ("sklearnex", ["https://github.com/intel"], ["https://github.com/intel/scikit-learn-intelex"], "PASS"),
    ("sklearnex", ["https://uxlfoundation.github.io/scikit-learn-intelex"],
     ["https://uxlfoundation.github.io/scikit-learn-intelex/quickstart"], "PASS"),
    ("sklearnex", ["https://github.com/intel"], ["https://github.com/intellectual/tool"], "FAIL"),
    ("NVIDIA NIM", ["https://nvidia.com"], ["https://www.intel.com/docs"], "FAIL"),
    ("NVIDIA NIM", None, ["https://www.intel.com/docs"], "OPEN"),
    ("NVIDIA NIM", ["https://nvidia.com"], ["https://nvidia.com.evil.example/docs"], "FAIL"),
    ("NVIDIA NIM", ["https://nvidia.com"], ["http://[invalid"], "OPEN"),
])
def test_authority_follows_recorded_owner_sources(product, owner_sources, citations, expected):
    current = {**_search(True), "product": product, "observed_at": "2026-10-01T12:00:00Z"}
    current["owner_sources"] = owner_sources
    current["answers"][0]["citations"] = citations
    previous = {**_search(True), "product": product, "observed_at": "2026-09-30T12:00:00Z"}
    ready = _ready(Evidence(current, "current.json"))

    card = build(replace(ready, product=product, past=(Evidence(previous, "previous.json"),)))

    assert card["actions"][11]["status"] == expected


def test_action_twelve_links_the_prior_scan_used_for_its_verdict(tmp_path):
    current = {**_search(True), "observed_at": "2026-10-01T12:00:00Z"}
    prior = {**_search(True), "observed_at": "2026-09-30T12:00:00Z"}
    older = {**prior, "observed_at": "2026-07-01T12:00:00Z"}
    unrelated = {**prior, "product": "Other"}
    ready = _ready(Evidence(current, "q4.json"))

    card = build(replace(ready, past=(Evidence(older, "older.json"), Evidence(unrelated, "other.json"),
                                     Evidence(prior, "q3.json"))))
    path = tmp_path / "scorecard.json"
    save_artifact("ai_ready_scorecard", card, path)

    action = load_artifact("ai_ready_scorecard", path)["actions"][11]
    assert action["status"] == "PASS"
    assert action["record"] == "q4.json"
    assert action["related_records"] == ["q3.json"]
    assert "[Evidence](q4.json), [Previous evidence](q3.json)" in markdown(card)
    assert "other.json" not in markdown(card)
    assert "older.json" not in markdown(card)


def test_agent_run_v1_accepts_preexisting_component_annotations(tmp_path):
    artifact = _replayed_agents(tmp_path)
    legacy = json.loads(artifact.read_text(encoding="utf-8"))
    legacy["sessions"][0]["component"] = 42
    artifact.write_text(json.dumps(legacy), encoding="utf-8")

    assert load_artifact("agent_run", artifact)["sessions"][0]["component"] == 42


def test_empty_component_cannot_select_an_unscoped_card(tmp_path, monkeypatch, capsys):
    agents = _replayed_agents(tmp_path)
    data = load_artifact("agent_run", agents)
    data["sessions"][0]["component"] = ""
    save_artifact("agent_run", data, agents)

    with pytest.raises(SystemExit) as error:
        _cli_card(tmp_path, monkeypatch, "--agents", str(agents), "--component", "", profile="sklearnex")

    assert error.value.code == 2
    assert "component label must be non-empty" in capsys.readouterr().err


def test_pilot_can_display_historical_choice_without_a_green_release():
    scan = _search(True)
    scan["scores"]["training"] = scan["scores"]["web"]
    scan["scores"]["web"] = {**scan["scores"]["web"], "status": "NOT RUN", "choice": None}
    ready = _ready(Evidence(scan, "choice.json"))

    card = build(replace(ready, pilot=True))

    assert card["choice"] == 10
    assert card["release"] == "YELLOW"


def test_a_superseded_report_with_problems_stays_open_not_fail():
    # eval_coverage.v1 carried needs label errors; with them the scorecard must say OPEN, not FAIL on the coverage.
    graph = {"artifact_name": "Example", "nodes": [{"id": "n1", "path_class": "core", "text": "Fit"}]}
    report = _coverage(graph, [])  # nothing mapped: weighted coverage is 0, which would be FAIL without problems
    report["controls"] = {"source_mix": {"real": 1}, "mostly_synthetic": False}
    report["problems"] = ["eval 'x' names an unknown need"]
    ready = replace(_ready(Evidence(_search(True), "choice.json")), coverage=Evidence(report, "coverage.json"))
    action = build(ready)["actions"][4]
    assert action["status"] == "OPEN"
    assert action["measurement"] == "Invalid coverage evidence (1 needs label errors)"


@pytest.mark.parametrize("stopped,unmapped", [("no_price", 0), (None, 1)])
def test_partial_mapping_keeps_controlled_coverage_open(stopped, unmapped):
    ready = _ready(Evidence())
    ready.coverage.data["mapper"].update(stopped=stopped, unmapped=unmapped)
    action = build(ready)["actions"][4]
    assert action["status"] == "OPEN"
    assert "partial" in action["measurement"].lower()
