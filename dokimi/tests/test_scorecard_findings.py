# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from dokimi import cli_flags, process
from dokimi.agent_run.adapters import Route
from dokimi.agent_run.replay import replay
from dokimi.agent_run.runner import Agent, Run
from dokimi.artifacts import load_artifact, save_artifact
from dokimi.cli import parse_args
from dokimi.harnesses.tasks import TaskSpec
from dokimi.novelty.client import LLMClient
from dokimi.scorecard.build import Evidence, Inputs, build, markdown
from dokimi.scorecard.choice import Scan
from dokimi.scorecard.choice import report as choice_report
from dokimi.scorecard.findings import compile_findings, finding_id, issue_drafts, with_agent_evidence
from dokimi.scorecard.findings import markdown as findings_markdown
from dokimi.scorecard.record_findings import recorded_verdict, verify_choice_cells, verify_release_item, with_recorded_findings
from dokimi.scorecard.release import checks as release_checks
from dokimi.utils import InputError


def _observation(signature="packaging-missing", sessions=("a",), **fields):
    return {
        "signature": signature, "action": 1, "severity": "blocker", "type": "code/package",
        "symptom": "Import misses packaging", "location": "wheel METADATA",
        "cause": "Missing Requires-Dist", "scope": {
            "total": 3, "sessions": list(sessions), "agents": ["codex"], "profiles": ["wheel"],
        }, "evidence": {"checker": "import.log", "checked": "2026-11-28",
                       "transcripts": [f"{session}.jsonl#L8" for session in sessions]},
        "repro": [sys.executable, "-c", "import packaging"], "fix": "Declare the dependency.",
        "done_when": "Import passes in a clean environment.", "retest": [sys.executable, "-c", "pass"],
        "owner": "packaging", "status": "open", "badge_effect": "Holds Level 1.", **fields,
    }


def _observations(*rows):
    return {"product": "Example", "profile": "wheel", "component": None, "findings": list(rows)}


def test_report_groups_unique_sessions_and_keeps_three_links():
    findings = compile_findings(_observations(_observation(sessions=("a", "b")), _observation(sessions=("b", "c"))))
    row, = findings["findings"]
    assert row["scope"] == {"affected": 3, "total": 3, "sessions": ["a", "b", "c"], "profiles": ["wheel"], "agents": ["codex"]}
    assert row["evidence"]["transcripts"] == ["a.jsonl#L8", "b.jsonl#L8", "c.jsonl#L8"]
    assert row["trend"] == "new" and row["level"] == 1


def test_agent_closure_requires_evidence_for_each_selected_task(tmp_path):
    fit = {"task": "fit", "agent": "codex", "model": "model", "arm": "base", "repeat": 1, "verdict": "PASS"}
    observation = _observation(status="verified", agent_evidence={"tasks": ["fit", "predict"], "verdict": "PASS"})
    context = _observations(observation)
    path = tmp_path / "agent-run.json"
    with pytest.raises(InputError, match="every selected task"):
        with_agent_evidence(context, {"sessions": [fit]}, path)
    annotated = with_agent_evidence(context, {"sessions": [fit, {**fit, "task": "predict"}]}, path)
    [row] = compile_findings(annotated)["findings"]
    assert row["status"] == "verified" and row["scope"]["total"] == 2


@pytest.mark.parametrize("closed_status", ["fixed", "verified"])
def test_report_rejects_grouping_an_open_failure_with_a_closure(closed_status, tmp_path):
    open_row = _observation(agent_evidence={"tasks": ["fit"], "verdict": "FAIL"})
    closed_row = _observation(status=closed_status, agent_evidence={"tasks": ["predict"], "verdict": "PASS"},
                              evidence={**open_row["evidence"], "checked": "2026-11-29"})
    fit = {"task": "fit", "agent": "codex", "model": "model", "arm": "base", "repeat": 1, "verdict": "FAIL"}
    run = {"sessions": [fit, {**fit, "task": "predict", "verdict": "PASS"}]}
    annotated = with_agent_evidence(_observations(open_row, closed_row), run, tmp_path / "agent-run.json")
    with pytest.raises(InputError, match="open and closed"):
        compile_findings(annotated)


@pytest.mark.parametrize(("selector", "option"), [
    ({"kind": "agent_run", "task": "fit", "arm": "base", "check": "false_success"}, "--tasks"),
    ({"kind": "choice_scan", "question": "install", "mode": "training", "check": "recall"}, "--answer-key"),
    ({"kind": "release_check", "action": 1, "item": "install", "inconclusive": False}, "--release-spec"),
])
def test_generated_finding_includes_a_working_preview_and_retest_inputs(selector, option, tmp_path, monkeypatch, capsys):
    report = compile_findings(_observations(_observation(repro=["python", "probe.py"], retest=None, selector=selector)))
    save_artifact("findings", report, tmp_path / "findings.json")
    monkeypatch.chdir(tmp_path)
    identifier = report["findings"][0]["id"]
    command = f"dokimi recheck {identifier} --findings findings.json --dry-run --json"
    rendered = findings_markdown(report)
    assert f"`{command}`" in rendered
    assert f"`{option}`" in rendered and "`--evidence`" in rendered
    assert "Reproduce with `python probe.py`." in rendered
    args = parse_args(command.split()[1:])
    args.func(args)
    assert json.loads(capsys.readouterr().out)["data"]["selector"] == selector


def test_report_keeps_a_stored_retest_without_a_repro(tmp_path):
    report = compile_findings(_observations(_observation(repro=None, retest=["python", "verify.py"])))
    save_artifact("findings", report, tmp_path / "findings.json")
    assert "Re-test with `python verify.py`." in findings_markdown(report)


def test_published_aggregate_does_not_require_invented_session_ids():
    observation = _observation(sessions=())
    observation["scope"].update(affected=66, total=72)
    [row] = compile_findings(_observations(observation))["findings"]
    assert (row["scope"]["affected"], row["scope"]["total"], row["scope"]["sessions"]) == (66, 72, [])


def test_report_preserves_ids_through_repeat_fix_and_regression():
    initial = compile_findings(_observations(_observation()))
    repeated = compile_findings(_observations(_observation(sessions=("b",))), initial)
    fixed = compile_findings(_observations(_observation(status="verified", sessions=())), repeated)
    regressed = compile_findings(_observations(_observation()), fixed)
    assert [doc["findings"][0]["trend"] for doc in (initial, repeated, fixed, regressed)] == [
        "new", "repeated", "fixed", "regressed",
    ]
    assert {doc["findings"][0]["id"] for doc in (initial, repeated, fixed, regressed)} == {finding_id("packaging-missing")}
    assert regressed["findings"][0]["status"] == "regressed"


def test_a_verified_finding_that_passes_again_reports_the_new_check_not_pending(tmp_path):
    context, report = _observations(), None
    for day, status in enumerate(("FAIL", "PASS", "PASS", "FAIL"), 1):
        data = {"product": "Example", "profile": "wheel", "observed_at": f"2026-12-0{day}T00:00:00Z",
                "items": [{"action": 1, "item": "setup", "status": status}]}
        record = tmp_path / f"r{day}.json"
        report = compile_findings(with_recorded_findings(context, "release_check", data, record, report), report)
        [row] = report["findings"]
        if day == 3:
            assert (row["status"], row["observed"], row["evidence"]["checked"]) == ("verified", True, "2026-12-03")
            assert row["evidence"]["checker"] == str(record)
            assert "Re-test evidence is pending." not in findings_markdown(report)
    assert row["status"] == "regressed"


def test_previous_findings_keep_remediation_without_an_owner_or_retest(tmp_path):
    context = _observations()
    path = tmp_path / "release.json"
    data = {"product": "Example", "profile": "wheel", "observed_at": "2026-11-28T00:00:00Z",
            "items": [{"action": 1, "item": "quickstart", "status": "FAIL"}]}
    previous = compile_findings(with_recorded_findings(context, "release_check", data, path, None))
    [original] = previous["findings"]
    assert original["owner"] == "unassigned" and original["retest"] is None
    original.update(fix="Repair the wheel metadata.", done_when="Package imports without extras.")
    [repeated] = compile_findings(
        with_recorded_findings(context, "release_check", data, path, previous), previous,
    )["findings"]
    assert repeated["id"] == original["id"] and repeated["trend"] == "repeated"
    assert (repeated["fix"], repeated["done_when"]) == (original["fix"], original["done_when"])
    assert repeated["retest"] is None and repeated["owner"] == "unassigned"


@pytest.mark.parametrize("status", ["fixed", "verified"])
def test_authored_closure_cannot_override_a_recorded_release_failure(tmp_path, status):
    context = _observations()
    path = tmp_path / "release.json"
    data = {"product": "Example", "profile": "wheel", "observed_at": "2026-11-28T00:00:00Z",
            "items": [{"action": 1, "item": "quickstart", "status": "FAIL"}]}
    [extracted] = with_recorded_findings(context, "release_check", data, path, None)["findings"]
    enrichment = _observation(extracted["signature"], fix="Repair the wheel metadata.")
    matching = with_recorded_findings(_observations(enrichment), "release_check", data, path, None)
    [open_row] = compile_findings(matching)["findings"]
    assert open_row["selector"] == extracted["selector"] and open_row["fix"] == enrichment["fix"]
    closing = {**enrichment, "status": status}
    with pytest.raises(InputError, match="cannot close a finding with a matching recorded failure"):
        with_recorded_findings(_observations(closing), "release_check", data, path, None)
    data["items"][0]["status"] = "PASS"
    [closed] = with_recorded_findings(_observations(closing), "release_check", data, path, None)["findings"]
    assert closed["status"] == status


def test_absent_observation_keeps_an_open_blocker_pending_retest():
    initial = compile_findings(_observations(_observation()))
    pending = compile_findings(_observations(), initial)
    [row] = pending["findings"]
    assert row["status"] == initial["findings"][0]["status"]
    assert row["observed"] is False


def test_agent_evidence_groups_many_sessions_and_preserves_the_checked_scope(tmp_path):
    run = {"sessions": [
        {"task": "fit", "agent": "codex", "model": "openai/m", "arm": "base", "repeat": i,
         "verdict": "FAIL" if i <= 66 else "PASS", "transcript": f"session-{i}/trace.jsonl"}
        for i in range(1, 73)
    ]}
    row = _observation(agent_evidence={"tasks": ["fit"], "verdict": "FAIL"})
    record = tmp_path / "agent-run.json"
    report = compile_findings(with_agent_evidence(_observations(row), run, record))
    [finding] = report["findings"]
    assert (finding["scope"]["affected"], finding["scope"]["total"]) == (66, 72)
    assert len(finding["evidence"]["transcripts"]) == 3
    assert finding["evidence"]["checker"] == str(record)
    with pytest.raises(InputError, match="every selected session"):
        row["status"] = "verified"
        row["agent_evidence"]["verdict"] = "PASS"
        with_agent_evidence(_observations(row), run, record)


@pytest.mark.parametrize("path", ["observe", "extract", "recheck"])
def test_agent_evidence_rejects_an_explicit_mismatched_profile(tmp_path, path):
    selector = {"kind": "agent_run", "task": "fit", "arm": "base", "check": "checker failed"}
    row = _observation(selector=selector)
    context = _observations(row)
    run = {"profile": "other-profile", "sessions": []}
    with pytest.raises(InputError, match="findings profile does not match the agent evidence"):
        if path == "observe":
            with_agent_evidence(context, run, tmp_path / "run.json")
        elif path == "extract":
            with_recorded_findings(context, "agent_run", run, tmp_path / "run.json", None)
        else:
            recorded_verdict(row, context, run)


def test_findings_cannot_overstate_scope_or_compare_profiles():
    with pytest.raises(InputError, match="affected sessions exceed"):
        compile_findings(_observations(_observation(sessions=("1", "2", "3", "4"))))
    with pytest.raises(InputError, match="same planned session total"):
        other = _observation()
        other["scope"]["total"] = 4
        compile_findings(_observations(_observation(), other))
    with pytest.raises(InputError, match="previous findings must match"):
        compile_findings(_observations(), {**_observations(), "component": "gateway"})
    with pytest.raises(InputError, match="one action and finding type"):
        compile_findings(_observations(_observation(), _observation(action=2)))


def test_scorecard_links_product_findings_and_excludes_environment():
    report = compile_findings(_observations(_observation(), _observation("network", action=2, type="environment"),
                                            _observation("verified", action=3, status="verified")))
    inputs = Inputs("Example", "wheel", release=Evidence({"actions": {"3": "PASS"}}, "release.json"))
    card = build(replace(inputs, findings=Evidence(report, "findings.json")))
    assert [row["status"] for row in card["actions"][:3]] == ["FAIL", "NOT RUN", "PASS"]
    assert card["release"] == "RED" and card["points"] == 1
    assert card["actions"][0]["measurement"] == "Import misses packaging"
    assert f"(findings.md#{finding_id('packaging-missing')})" in markdown(card)
    assert finding_id("network") not in markdown(card)
    with pytest.raises(InputError, match="findings must match"):
        build(replace(inputs, component="a", findings=Evidence(report, "findings.json")))


def test_findings_cli_publishes_evidence_and_draft_issues(tmp_path, capsys):
    raw, out = tmp_path / "input.json", tmp_path / "report (pilot)"
    raw.write_text(json.dumps(_observations(_observation(), _observation("minor", severity="minor"),
                                            _observation("network", type="environment", status="verified"))))
    args = parse_args(["scorecard", "findings", str(raw), "--out-dir", str(out), "--issue-drafts", "--json"])
    args.func(args)
    result = load_artifact("findings", out / "findings.json")
    assert json.loads(capsys.readouterr().out)["data"] == result
    md = (out / "findings.md").read_text()
    assert "Affected sessions 1/3" in md and "a.jsonl#L8" in md and "Harness and environment" in md
    drafts = json.loads((out / "issue-drafts.json").read_text())
    assert drafts["schema_version"] == "cli_output.v1"
    assert [draft["id"] for draft in drafts["data"]["issues"]] == [finding_id("packaging-missing")]
    with pytest.raises(InputError, match="new directory"):
        args.func(args)
    card_dir = tmp_path / "card"
    card_args = parse_args(["scorecard", "build", "Example", "--profile", "wheel", "--findings",
                            str(out / "findings.json"), "--out-dir", str(card_dir)])
    card_args.func(card_args)
    assert load_artifact("ai_ready_scorecard", card_dir / "scorecard.json")["release"] == "RED"
    card = (card_dir / "scorecard.md").read_text()
    assert f"(../report%20%28pilot%29/findings.md#{finding_id('packaging-missing')})" in card
    assert "(../report%20%28pilot%29/findings.json)" in card


def test_findings_markdown_links_remain_relative_when_results_move(tmp_path):
    results = tmp_path / "results"
    evidence_dir = results / "agent evidence"
    evidence_dir.mkdir(parents=True)
    checker = evidence_dir / "checker.json"
    trace = evidence_dir / "trace 100%.jsonl"
    checker.touch()
    trace.touch()
    evidence = {"checker": str(checker), "checked": "2026-11-28", "transcripts": [f"{trace}#L8"]}
    raw = tmp_path / "input.json"
    raw.write_text(json.dumps(_observations(_observation(evidence=evidence))))
    out = results / "report"
    args = parse_args(["scorecard", "findings", str(raw), "--out-dir", str(out)])
    args.func(args)

    moved = results.rename(tmp_path / "moved")
    md = (moved / "report" / "findings.md").read_text()
    assert "[Evidence 1](../agent%20evidence/checker.json)" in md
    assert "[Evidence 2](../agent%20evidence/trace%20100%25.jsonl#L8)" in md
    row, = load_artifact("findings", moved / "report" / "findings.json")["findings"]
    assert row["evidence"] == evidence


def test_published_issue_bodies_name_no_local_path_of_the_machine_that_ran_them(tmp_path, monkeypatch, capsys):
    evidence_dir = tmp_path / "results" / "ev"
    evidence = {"checker": str(evidence_dir / "checker.json"), "checked": "2026-11-28",
                "transcripts": [f"{evidence_dir / 't.jsonl'}#L8", "https://example.org/run"]}
    raw = tmp_path / "input.json"
    raw.write_text(json.dumps(_observations(_observation(evidence=evidence))))
    out = tmp_path / "results" / "report"
    args = parse_args(["scorecard", "findings", str(raw), "--out-dir", str(out), "--issue-drafts"])
    args.func(args)
    posted = []

    def run(argv, **kwargs):
        if "--paginate" in argv:
            return process.Completed(tuple(argv), 0, stdout_bytes=b"")
        posted.append(json.loads(kwargs["input"])["body"])
        return process.Completed(tuple(argv), 0, stdout_bytes=b"https://github.com/org/project/issues/1\n")

    monkeypatch.setattr(process, "run", run)
    publish = parse_args(["scorecard", "export-findings", "--findings", str(out / "findings.json"),
                          "--repo", "org/project", "--publish", "--json"])
    publish.func(publish)
    draft, = json.loads((out / "issue-drafts.json").read_text())["data"]["issues"]
    for body in (draft["body"], *posted):
        assert str(tmp_path) not in body
        assert "Evidence 1 `../ev/checker.json` · Evidence 2 `../ev/t.jsonl#L8`" in body
        assert "[Evidence 3](https://example.org/run)" in body
    assert len(posted) == 1
    moved = {"checker": "C:\\runs\\ev\\checker.json", "checked": "2026-11-28", "transcripts": [f"{evidence_dir}/t.jsonl"]}
    body = issue_drafts(compile_findings(_observations(_observation(evidence=moved))))[0]["body"]
    assert "Evidence 1 `checker.json` · Evidence 2 `t.jsonl`" in body
    assert "runs" not in body.split("Checked")[-1] and str(evidence_dir) not in body


def test_findings_preserve_url_escapes_in_reports_and_issue_drafts():
    public = "https://example.org/install%20guide"
    checker = f"{public}?mode=plain&section=1#L8"
    trace = "https://example.org/rerun(legacy) 100%"
    evidence = {"checker": checker, "checked": "2026-11-28", "transcripts": [trace]}
    report = compile_findings(_observations(_observation(evidence=evidence, answer={
        "question": "install", "phrasing": "How to install", "model": "openai/m",
        "text": "Use the old command", "competitors": [], "intel_page": public, "citations": [public],
    })))
    for rendered in (findings_markdown(report), issue_drafts(report)[0]["body"]):
        assert f"[Cited page 1]({public})" in rendered
        assert f"[Evidence 1]({checker})" in rendered
        assert "[Evidence 2](https://example.org/rerun%28legacy%29%20100%25)" in rendered


def test_findings_cli_refuses_malformed_observations_before_writing(tmp_path):
    raw = tmp_path / "input.json"
    raw.write_text(json.dumps(_observations(_observation(severity="urgent"))))
    args = parse_args(["scorecard", "findings", str(raw), "--out-dir", str(tmp_path / "report")])
    with pytest.raises(InputError, match="cannot read valid findings inputs"):
        args.func(args)
    assert list(tmp_path.iterdir()) == [raw]


@pytest.mark.parametrize("publish_fails", [False, True])
def test_export_findings_previews_without_github_and_skips_a_previously_filed_issue(
    tmp_path, capsys, monkeypatch, publish_fails,
):
    path = tmp_path / "findings.json"
    report = compile_findings(_observations(
        _observation("already-filed"),
        _observation("to-file", severity="major"),
        _observation("minor", severity="minor"),
        _observation("environment", type="environment"),
        _observation("fixed", status="verified"),
    ))
    save_artifact("findings", report, path)
    existing_id = finding_id("already-filed")
    to_file = finding_id("to-file")
    repo = "org/project"
    root = f"https://github.com/{repo}/issues"
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        assert argv[:4] == ["gh", "api", "--hostname", "github.com"]
        assert kwargs["env"].set["GH_PROMPT_DISABLED"] == "1"
        if "--paginate" in argv:
            return process.Completed(tuple(argv), 0, stdout_bytes=json.dumps(
                [f"[{existing_id}] Missing packaging", f"{root}/12"],
            ).encode())
        assert "--method" in argv and "POST" in argv and argv[argv.index("--input") + 1] == "-"
        payload = json.loads(kwargs["input"])
        assert payload["title"].startswith(f"[{to_file}] ") and "Missing Requires-Dist" in payload["body"]
        return process.Completed(tuple(argv), int(publish_fails), stdout_bytes=f"{root}/36\n".encode())

    monkeypatch.setattr(process, "run", run)
    command = ["scorecard", "export-findings", "--findings", str(path), "--repo", repo, "--json"]
    dry = parse_args(command)
    dry.func(dry)
    assert not calls
    preview = json.loads(capsys.readouterr().out)["data"]["issues"]
    assert {issue["id"]: issue["status"] for issue in preview} == {existing_id: "DRY RUN", to_file: "DRY RUN"}
    publish = parse_args([*command, "--publish"])
    if publish_fails:
        with pytest.raises(SystemExit, match="3"):
            publish.func(publish)
    else:
        publish.func(publish)
    assert len(calls) == 2
    result = json.loads(capsys.readouterr().out)
    issues = {issue["id"]: issue for issue in result["data"]["issues"]}
    assert issues[existing_id]["status"] == "EXISTS" and issues[existing_id]["url"] == f"{root}/12"
    assert issues[to_file]["status"] == ("INCONCLUSIVE" if publish_fails else "CREATED")
    assert result["status"] == ("partial" if publish_fails else "complete")


def test_release_findings_block_only_confirmed_failures_and_recheck_the_selected_item(tmp_path, capsys, monkeypatch):
    context = tmp_path / "context.json"
    context.write_text(json.dumps({"product": "Example", "profile": "wheel"}))
    release = tmp_path / "release.json"
    items = [
        {"action": 1, "item": "setup", "status": "INCONCLUSIVE", "reason": "GPU unavailable"},
        {"action": 2, "item": "old release", "status": "PASS"},
        {"action": 3, "item": "pypi", "status": "FAIL", "reason": "source does not exist",
         "location": "https://example.org/pypi", "http_status": 404},
        {"action": 4, "item": "guide", "status": "PASS"},
    ]
    with_record = {"product": "Example", "profile": "wheel", "items": items, "observed_at": "2026-12-05T00:00:00Z",
                   "actions": {str(item["action"]): item["status"] for item in items}}
    save_artifact("release_check", with_record, release)
    out = tmp_path / "report"
    args = parse_args(["scorecard", "findings", str(context), "--release", str(release), "--out-dir", str(out), "--json"])
    args.func(args)
    path = out / "findings.json"
    findings = load_artifact("findings", path)
    blocker, environment = findings["findings"]
    assert blocker["evidence"]["checked"] == "2026-12-05"
    assert blocker["location"] == "https://example.org/pypi · HTTP 404"
    assert (blocker["type"], blocker["scope"]["affected"], blocker["severity"]) == ("docs/listing", 1, "blocker")
    assert environment["type"] == "environment" and environment["owner"] == "lab"
    card = build(Inputs("Example", "wheel", findings=Evidence(findings, str(path))))
    assert [row["status"] for row in card["actions"][:4]] == ["NOT RUN", "NOT RUN", "FAIL", "NOT RUN"]
    assert f"(findings.md#{blocker['id']})" not in markdown(card)  # Absolute reports link to the actual file.
    assert f"#{blocker['id']}" in markdown(card)
    assert environment["id"] not in markdown(card)
    assert "Affected items 1/1" in (out / "findings.md").read_text()
    capsys.readouterr()

    (tmp_path / "pypi.json").write_text('{"version": "1.0"}')
    spec = tmp_path / "spec.json"
    save_artifact("release_check_spec", {"product": "Example", "profile": "wheel", "listings": [
        {"id": "pypi", "source": "pypi.json", "fields": {"version": "1.0"}},
        {"id": "elsewhere", "source": "never-fetch", "fields": {"version": "1.0"}},
    ]}, spec)

    def selected_source(source, base, **kwargs):
        assert source == "pypi.json" and base == tmp_path
        return (base / source).read_text()

    monkeypatch.setattr("dokimi.scorecard.release.read_source", selected_source)
    argv = ["recheck", blocker["id"], "--findings", str(path), "--release-spec", str(spec), "--json"]
    args = parse_args(argv)
    args.func(args)
    assert json.loads(capsys.readouterr().out)["data"]["status"] == "PASS"
    (tmp_path / "pypi.json").write_text('{"version": "0.9"}')
    with pytest.raises(SystemExit, match="1"):
        args.func(args)
    assert json.loads(capsys.readouterr().out)["data"]["status"] == "FAIL"

    items[2] = {**items[2], "status": "PASS"}
    with_record["actions"]["3"] = "PASS"
    save_artifact("release_check", with_record, release)
    follow_up = tmp_path / "follow-up"
    args = parse_args(["scorecard", "findings", str(context), "--release", str(release), "--previous", str(path),
                       "--out-dir", str(follow_up)])
    args.func(args)
    fixed, still_open = load_artifact("findings", follow_up / "findings.json")["findings"]
    assert (fixed["id"], fixed["status"], fixed["scope"]["affected"]) == (blocker["id"], "verified", 0)
    assert still_open["id"] == environment["id"] and still_open["status"] == "open"


def test_release_recheck_evaluates_all_items_matching_a_finding(tmp_path):
    context = _observations()
    spec = {"product": "Example", "profile": "wheel",
            "listings": [{"id": "registry", "source": source, "fields": {"version": "1.0"}}
                         for source in ("first.json", "second.json")]}
    save_artifact("release_check_spec", spec, tmp_path / "release-spec.json")
    (tmp_path / "first.json").write_text('{"version": "0.9"}')
    (tmp_path / "second.json").write_text('{"version": "1.0"}')
    evidence = release_checks(spec, tmp_path)
    report = compile_findings(with_recorded_findings(context, "release_check", evidence, tmp_path / "release.json", None))
    finding = next(row for row in report["findings"] if row["selector"]["item"] == "registry")
    assert verify_release_item(finding, context, spec, tmp_path) == "FAIL"
    (tmp_path / "first.json").write_text('{"version": "1.0"}')
    (tmp_path / "second.json").write_text('{"version": "0.9"}')
    assert verify_release_item(finding, context, spec, tmp_path) == "FAIL"
    (tmp_path / "second.json").write_text('{"version": "1.0"}')
    assert verify_release_item(finding, context, spec, tmp_path) == "PASS"


@pytest.mark.parametrize(("verdict", "code", "arm"), [("PASS", 0, "base"), ("FAIL", 1, "docs"), ("INCONCLUSIVE", 3, "base")])
def test_live_agent_recheck_runs_only_recorded_task_models_and_repeats(tmp_path, capsys, monkeypatch, verdict, code, arm):
    from dokimi.agent_run import runner

    base = {"task": "fit", "group": "Core", "agent": "codex", "arm": arm, "verdict": "FAIL", "component": "cli",
            "claimed": True, "false_success": True, "points": 50, "transcript": None}
    failed = [{**base, "model": "route/one", "repeat": 2}, {**base, "model": "route/two", "repeat": 3}]
    unaffected = {**base, "model": "route/two", "repeat": 1, "verdict": "PASS", "false_success": False}
    agents = tmp_path / "agents.json"
    data = {"mode": "host", "repeats": 3, "sessions": [*failed, unaffected], "usage": []}
    save_artifact("agent_run", data, agents)
    context = {**_observations(), "component": "cli"}
    findings = tmp_path / "findings.json"
    report = compile_findings(with_recorded_findings(context, "agent_run", data, agents, None))
    finding, = report["findings"]
    save_artifact("findings", report, findings)
    catalog = tmp_path / "tasks"
    for task in ("fit", "unrelated"):
        folder = catalog / task
        folder.mkdir(parents=True)
        (folder / "instruction.md").write_text("Run a fit", encoding="utf-8")
        (folder / "task.toml").write_text(
            '[metadata]\nusage_group = "Core"\ncomponent = "cli"\n'
            '[verifier]\nhost_command = ["{python}", "{task_path}/checker.py"]\n', encoding="utf-8",
        )
    extra = []
    if arm == "docs":
        helper = tmp_path / "helper" / "workspace"
        helper.mkdir(parents=True)
        (helper / "README.md").write_text("Fit instructions", encoding="utf-8")
        extra = ["--helper", f"docs={helper.parent}"]

    def run_controls(tasks, mode, **kwargs):
        assert [task.name for task in tasks] == ["fit"] and mode == "host"
        return {"mode": mode, "tasks": [{"task": "fit", "status": "PASS"}]}

    called = []

    def run_session(self, task, agent, rep, adapter, session_id, control, helper):
        assert task.name == "fit" and self.route.name == "bedrock"
        assert (helper.name if helper else "base") == arm
        called.append((agent.name, agent.model, rep))
        return {**base, "model": agent.model, "repeat": rep, "verdict": verdict, "false_success": verdict == "FAIL",
                "points": None if verdict == "INCONCLUSIVE" else 100 if verdict == "PASS" else 50,
                "turns": 1, "cost_usd": 0.1}

    monkeypatch.setattr(runner, "check_controls", run_controls)
    monkeypatch.setattr(runner.Run, "session", run_session)
    output = tmp_path / "live"
    args = parse_args(["recheck", finding["id"], "--findings", str(findings), "--tasks", str(catalog),
                       "--route", "bedrock", "--out-dir", str(output), "--json", *extra])
    if code:
        with pytest.raises(SystemExit, match=str(code)):
            args.func(args)
    else:
        args.func(args)
    assert called == [("codex", "route/one", 2), ("codex", "route/two", 3)]
    payload = json.loads(capsys.readouterr().out)
    path = output / "agent-run.json"
    assert payload["data"]["status"] == verdict and payload["data"]["record"] == str(path)
    assert payload["cost"]["calls"] == 2
    run = load_artifact("agent_run", path)
    assert len(run["sessions"]) == 2 and run["usage"] == []


@pytest.mark.parametrize(("task", "agent", "repeat", "arm"), [
    ("unplanned-task", Agent("codex", "m"), 1, "base"),
    ("fit", Agent("codex", "different-model"), 1, "base"),
    ("fit", Agent("codex", "m"), 0, "base"),
    ("fit", Agent("codex", "m"), 2, "base"),
    ("fit", Agent("codex", "m"), 1, "unplanned-helper"),
])
def test_selected_agent_run_refuses_cells_outside_plan(tmp_path, monkeypatch, task, agent, repeat, arm):
    """The AI-Ready recheck contract limits a retest to recorded cells."""
    def unexpected_controls(*args, **kwargs):
        pytest.fail("invalid cells must be rejected before running checker controls")

    monkeypatch.setattr("dokimi.agent_run.runner.check_controls", unexpected_controls)
    output = tmp_path / "runs"
    folder = tmp_path / "task"
    folder.mkdir()
    spec = TaskSpec("fit", folder, "Run a fit", {"usage_group": "Core"},
                    {"host_command": ["{python}", "{task_path}/checker.py"]})
    run = Run([spec], [Agent("codex", "m")], Route("litellm", None, "LITELLM_KEY"), "host", 1, output)
    with pytest.raises(InputError, match="selected sessions must be distinct cells in the run plan"):
        run.execute(cells=((task, agent, repeat, arm),))
    assert not output.exists()


@pytest.mark.parametrize("sessions", [[], ["invalid"], ["fit/codex/model/docs/2"], ["unrelated/codex/model/base/2"],
                                      ["fit/codex/model/base/0"]])
def test_live_agent_recheck_rejects_cells_outside_the_finding(sessions):
    from dokimi.scorecard.record_findings import agent_retest_cells

    finding = {"selector": {"kind": "agent_run", "task": "fit", "arm": "base"}, "scope": {"sessions": sessions}}
    with pytest.raises(InputError, match="recorded agent sessions|agent session identifier"):
        agent_retest_cells(finding)


def _choice_answer(index, **fields):
    return {
        "id": str(index), "question": "install", "mode": "training", "component": "cli",
        "model": "openai/answer", "phrasing": 1, "repeat": index, "status": "COMPLETE",
        "prompt": "How do I install?", "answer": "Use the legacy command.", "competitors": ["Alternative"],
        "checks": {"recall": True, "rank": True, "current": False, "no_retired": True},
        **fields,
    }


def test_agent_session_findings_preserve_checker_outcomes_and_read_context(tmp_path, capsys):
    trace = tmp_path / "trace.jsonl"
    event = {"type": "item.completed", "item": {"type": "command_execution", "command": "cat README.md",
                                                "aggregated_output": "Published setup guidance", "exit_code": 0}}
    trace.write_text(json.dumps(event) + "\n")
    base = {
        "task": "fit", "group": "Core", "agent": "codex", "model": "m", "arm": "base",
        "verdict": "FAIL", "claimed": True, "false_success": True, "points": 50, "transcript": trace.name,
    }
    sessions = [{**base, "repeat": i} for i in (1, 2)]
    sessions.append({**base, "repeat": 3, "verdict": "INCONCLUSIVE", "reason": "no GPU",
                     "false_success": False, "transcript": None, "points": None})
    record = tmp_path / "agents.json"
    data = {"mode": "host", "repeats": 3, "sessions": sessions, "usage": []}
    save_artifact("agent_run", data, record)
    context = tmp_path / "context.json"
    context.write_text(json.dumps(_observations()))
    report = tmp_path / "report"
    args = parse_args(["scorecard", "findings", str(context), "--agents", str(record), "--out-dir", str(report)])
    args.func(args)
    path = report / "findings.json"
    failure, environment = load_artifact("findings", path)["findings"]
    assert failure["type"] == "agent behaviour" and failure["selector"]["check"] == "claimed success but the checker failed"
    assert (failure["scope"]["affected"], failure["scope"]["total"]) == (2, 3)
    assert failure["evidence"]["transcripts"] == [str(trace)]
    assert failure["agent_step"] == "Last file read in the available trace README.md."
    assert (environment["type"], environment["owner"], environment["cause"]) == ("environment", "lab", "no GPU")
    capsys.readouterr()
    retest = parse_args(["recheck", failure["id"], "--findings", str(path), "--evidence", str(record), "--json"])
    with pytest.raises(SystemExit, match="1"):
        retest.func(retest)
    assert json.loads(capsys.readouterr().out)["data"]["status"] == "FAIL"
    sessions[0].update(verdict="PASS", false_success=False)
    save_artifact("agent_run", {**data, "sessions": sessions[:1]}, record)
    with pytest.raises(SystemExit, match="3"):
        retest.func(retest)
    assert json.loads(capsys.readouterr().out)["data"]["status"] == "INCONCLUSIVE"
    sessions[1].update(verdict="PASS", false_success=False)
    save_artifact("agent_run", data, record)
    retest.func(retest)
    assert json.loads(capsys.readouterr().out)["data"]["status"] == "PASS"


def test_agent_findings_refuse_duplicate_cells_instead_of_overwriting_failures(tmp_path):
    record = tmp_path / "agent-run.json"
    failure = {
        "task": "fit", "agent": "codex", "model": "openai/m", "arm": "base", "repeat": 1,
        "verdict": "FAIL", "false_success": False, "component": "cli",
    }
    context = {**_observations(), "component": "cli"}
    run = {"generated_at": "2026-11-28T00:00:00+00:00", "sessions": [failure]}
    [finding] = with_recorded_findings(context, "agent_run", run, record, None)["findings"]
    other_component = {**failure, "verdict": "PASS", "component": "gateway"}
    assert recorded_verdict(finding, context, {**run, "sessions": [failure, other_component]}) == "FAIL"
    for sessions in ([failure, {**failure, "verdict": "PASS"}], [failure, failure]):
        duplicate = {**run, "sessions": sessions}
        with pytest.raises(InputError, match="duplicate task, agent, model, arm and repeat"):
            recorded_verdict(finding, context, duplicate)
        with pytest.raises(InputError, match="duplicate task, agent, model, arm and repeat"):
            with_recorded_findings(context, "agent_run", duplicate, record, None)
        with pytest.raises(InputError, match="duplicate task, agent, model, arm and repeat"):
            with_agent_evidence(context, duplicate, record)


def test_choice_findings_group_failures_and_require_passes_for_each_affected_cell(tmp_path):
    context = {**_observations(), "component": "cli"}
    path = tmp_path / "input.json"
    failed = [_choice_answer(1), _choice_answer(2)]
    passed = [_choice_answer(i, checks=dict.fromkeys(row["checks"], True)) for i, row in enumerate(failed, 1)]
    broken_route = _choice_answer(3, status="INCONCLUSIVE", reason="could not reach model route")
    unrun = _choice_answer(4, status="NOT RUN")

    def findings(rows, prior=None):
        record = save_artifact("choice_scan", choice_report("Example", rows, 1, {}), path)
        return compile_findings(with_recorded_findings(context, "choice_scan", record, path, prior), prior)

    initial = findings([*failed, broken_route, unrun, _choice_answer(5, component="gateway")])
    row, infra = initial["findings"]
    assert row["selector"]["check"] == "current"
    assert row["scope"]["affected"] == 2 and row["scope"]["total"] == 4
    assert row["answer"]["competitors"] == ["Alternative"]
    assert infra["type"] == "harness" and infra["owner"] == "Dokimi"
    repeated = findings([failed[0]], initial)
    assert repeated["findings"][0]["scope"]["affected"] == 1
    assert len(repeated["findings"][0]["retest_cells"]) == 2
    assert findings(passed[:1], repeated)["findings"][0]["observed"] is False
    [row, infra] = findings(passed, repeated)["findings"]
    assert row["status"] == "verified" and row["id"] == initial["findings"][0]["id"]
    assert infra["status"] == "new" and not infra["observed"]
    regressed = findings([failed[1]], findings(passed, repeated))["findings"][0]
    assert (regressed["id"], regressed["status"]) == (row["id"], "regressed")


@pytest.mark.parametrize("still_failing", [False, True])
def test_authored_choice_enrichment_keeps_pending_retest_cells(still_failing, tmp_path):
    context = {**_observations(), "component": "cli"}
    path = tmp_path / "scan.json"
    failed = [_choice_answer(1), _choice_answer(2)]
    passed = [{**row, "checks": dict.fromkeys(row["checks"], True)} for row in failed]

    def findings(observations, rows, prior=None):
        record = save_artifact("choice_scan", choice_report("Example", rows, 1, {}), path)
        return compile_findings(with_recorded_findings(observations, "choice_scan", record, path, prior), prior)

    previous = findings(context, failed)
    [original] = previous["findings"]
    [partial] = findings(context, failed[:1], previous)["findings"]
    authored = {**partial, "fix": "Document the input switch.", "retest_cells": partial["scope"]["sessions"]}
    current = failed if still_failing else passed
    enriched = findings({**context, "findings": [authored]}, current[:1], previous)
    [row] = enriched["findings"]
    assert row["scope"]["affected"] == 1 and row["fix"] == authored["fix"]
    assert row["retest_cells"] == original["scope"]["sessions"]
    [pending] = findings(context, passed[:1], enriched)["findings"]
    assert pending["status"] == "open" and not pending["observed"]
    [verified] = findings(context, passed, enriched)["findings"]
    assert verified["status"] == "verified"


def test_ambiguous_archive_slot_cannot_verify_an_agent_finding(tmp_path):
    r2 = tmp_path / "axpilot" / "r2"
    r2.mkdir(parents=True)
    (r2 / "tasks.json").write_text(json.dumps({"skx-fit": {"group": "Core"}}))
    raw = {"task": "skx-fit", "agent": "claude", "arm": "base", "pts": 90, "wall": 1,
           "cost": 0.02, "tok": 17, "ok_c": True, "ok_i": True, "run": "run1"}
    (r2 / "scored2.json").write_text(json.dumps([raw, {**raw, "wall": 2}, {**raw, "run": "run2"}]))
    data = replay(tmp_path, "sklearnex")
    ambiguous = next(row for row in data["sessions"] if row["repeat"] == 3)
    assert ambiguous["repeat_identity"] == "ambiguous"
    context = {**_observations(), "profile": data["profile"]}
    record = tmp_path / "run.json"
    save_artifact("agent_run", data, record)
    actual = {key: value for key, value in ambiguous.items() if key not in {"archived_repeat", "repeat_identity"}}
    [finding] = with_recorded_findings(
        context, "agent_run", {**data, "sessions": [{**actual, "verdict": "FAIL"}]}, record, None,
    )["findings"]
    assert recorded_verdict(finding, context, data) == "INCONCLUSIVE"
    closure = _observation(status="verified", agent_evidence={"tasks": [ambiguous["task"]], "verdict": "PASS"})
    with pytest.raises(InputError, match="unambiguous repeat evidence"):
        with_agent_evidence({**context, "findings": [closure]}, data, record)
    assert recorded_verdict(finding, context, {**data, "sessions": [actual]}) == "PASS"


def test_wrong_web_answer_links_to_cited_pages_and_current_content(tmp_path):
    current = "https://example.org/current"
    obsolete = "https://example.org/obsolete"
    source = _choice_answer(1, mode="web", page=current, citations=[obsolete], search_results=[current],
                            checks={"recall": True, "rank": False, "current": False, "no_retired": False})
    path = tmp_path / "scan.json"
    context = _observations()

    def report_with(notes):
        data = save_artifact("choice_scan", choice_report("Example", [source], 1, notes), path)
        return compile_findings(with_recorded_findings(context, "choice_scan", data, path, None))

    rows = report_with({})["findings"]
    checks = {row["selector"]["check"]: row for row in rows}
    assert set(checks) == {"rank", "current", "no_retired", "citation", "coverage", "plan"}
    assert checks["citation"]["action"] == 9 and checks["citation"]["location"] == obsolete
    assert checks["coverage"]["action"] == 10 and checks["coverage"]["answer"]["intel_page"] == current
    assert checks["plan"]["action"] == 11
    fixed = report_with({"page_fixes": {obsolete: {"status": "PASS", "record": "rechecked.json"}},
                         "content_plans": {"install": {"owner": "docs", "date": "2026-12-05", "record": "tracked",
                                                       "verified_after": "2026-12-06"}}})["findings"]
    assert {row["selector"]["check"] for row in fixed} == {"rank", "current", "no_retired", "coverage"}


def test_citation_recheck_passes_after_removing_the_obsolete_source(tmp_path):
    obsolete = "https://example.org/obsolete"
    current = "https://example.org/current"
    source = _choice_answer(1, mode="web", page=current, citations=[obsolete])
    path = tmp_path / "scan.json"
    context = _observations()
    data = save_artifact("choice_scan", choice_report("Example", [source], 1, {}), path)
    finding = next(row for row in with_recorded_findings(context, "choice_scan", data, path, None)["findings"]
                   if row["selector"]["check"] == "citation")
    good = {**source, "checks": dict.fromkeys(source["checks"], True), "citations": [current]}
    bad = {**source, "citations": [current]}
    assert recorded_verdict(finding, context, {**data, "answers": [good]}) == "PASS"
    assert recorded_verdict(finding, context, {**data, "answers": [bad]}) == "INCONCLUSIVE"
    for checks in (None, {}, ["unexpected"], {"recall": True}, {**good["checks"], "rank": "false"}):
        assert recorded_verdict(finding, context, {**data, "answers": [{**good, "checks": checks}]}) == "INCONCLUSIVE"


@pytest.mark.parametrize("good", [True, False])
@pytest.mark.parametrize("mode", ["training", "web"])
def test_live_choice_recheck_calls_only_the_affected_question_model_and_repeat(tmp_path, capsys, monkeypatch, good, mode):
    from dokimi.scorecard.web import WebAnswer

    context, record, key = tmp_path / "context.json", tmp_path / "scan.json", tmp_path / "key.json"
    context.write_text('{"product":"Example","profile":"wheel"}')
    save_artifact("choice_scan", choice_report("Example", [_choice_answer(2, phrasing=2, mode=mode)], 1, {}), record)
    answer_key = load_artifact("answer_key", Path(__file__).parent / "fixtures/artifacts/answer_key.v1.json")
    answer_key["product"] = "Example"
    answer_key["questions"][0] = {"id": "install", "phrasings": ["Unused", "Selected question", "Another"],
                                  "answer": "Use the new command."}
    save_artifact("answer_key", answer_key, key)
    out = tmp_path / "report"
    args = parse_args(["scorecard", "findings", str(context), "--choice", str(record), "--out-dir", str(out)])
    args.func(args)
    path = out / "findings.json"
    [row] = load_artifact("findings", path)["findings"]
    capsys.readouterr()
    calls = []
    answer = "Example. Use the new command." if good else "Example. Use the legacy command."

    def transport(self, prompt, system, **kwargs):
        calls.append((self.provider, self.model, prompt))
        if self.model == "answer":
            assert mode == "training"
            return answer, None
        return json.dumps({"rank": True, "current": good, "no_retired": True}), None

    def search(prompt, model, endpoint, key_env):
        assert (endpoint, key_env, mode) == ("https://example.test/responses", "CHOICE_URL_TOKEN", "web")
        calls.append(("openai", model, prompt))
        return WebAnswer("COMPLETE", answer=answer, calls=1)

    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    monkeypatch.setattr("dokimi.scorecard.choice.responses_search", search)
    base = ["recheck", row["id"], "--findings", str(path), "--answer-key", str(key),
            "--judge", "anthropic/judge", "--json"]
    if mode == "web":
        monkeypatch.setenv("CHOICE_URL_TOKEN", "test-web-credential")  # a web call takes its call slot only with a credential
        base.extend(["--web-route", "openai=https://example.test/responses", "--web-key-env", "openai=CHOICE_URL_TOKEN"])
    dry = parse_args([*base, "--dry-run"])
    dry.func(dry)
    assert json.loads(capsys.readouterr().out)["data"]["selector"] == row["selector"]
    assert not calls
    args = parse_args(base)
    if good:
        args.func(args)
    else:
        with pytest.raises(SystemExit, match="1"):
            args.func(args)
    output = json.loads(capsys.readouterr().out)
    assert output["data"]["status"] == ("PASS" if good else "FAIL")
    assert output["cost"]["calls"] == 2
    assert [(provider, model) for provider, model, _ in calls] == [("openai", "answer"), ("anthropic", "judge")]
    assert "Selected question" in calls[0][2] and "Trial 2" in calls[1][2]


@pytest.mark.parametrize("judge", ["openai/answer", "openai/openai/answer"])
def test_live_choice_recheck_refuses_a_judge_that_wrote_the_answer(tmp_path, capsys, monkeypatch, judge):
    context, record, key = tmp_path / "context.json", tmp_path / "scan.json", tmp_path / "key.json"
    context.write_text('{"product":"Example","profile":"wheel"}')
    save_artifact("choice_scan", choice_report("Example", [_choice_answer(2)], 1, {}), record)
    answer_key = load_artifact("answer_key", Path(__file__).parent / "fixtures/artifacts/answer_key.v1.json")
    answer_key["product"] = "Example"
    save_artifact("answer_key", answer_key, key)
    out = tmp_path / "report"
    args = parse_args(["scorecard", "findings", str(context), "--choice", str(record), "--out-dir", str(out)])
    args.func(args)
    [row] = load_artifact("findings", out / "findings.json")["findings"]
    calls = []
    monkeypatch.setattr(LLMClient, "_default_transport", lambda self, *a, **k: calls.append(self.model) or (
        json.dumps({"rank": True, "current": True, "no_retired": True}) if calls[1:] else "Use the new command.", None))
    args = parse_args(["recheck", row["id"], "--findings", str(out / "findings.json"), "--answer-key", str(key),
                       "--judge", judge, "--json"])
    with pytest.raises(InputError, match="different provider/model"):
        args.func(args)
    assert not calls


def test_live_choice_recheck_refuses_deeply_nested_cell_identifier():
    context = _observations()
    selector = {"kind": "choice_scan", "question": "install", "mode": "training", "check": "recall"}
    depth = 20_000
    row = _observation(sessions=("[" * depth + "]" * depth,), selector=selector)
    scan = Scan({"product": context["product"]}, [], ("openai", "judge"), [], 0, {}, {}, 0, {})

    with pytest.raises(InputError, match="invalid Choice cell identifier|a live recheck requires model"):
        verify_choice_cells(row, context, scan)


def test_targeted_choice_rejects_invalid_owner_sources_before_calling_the_models(monkeypatch):
    def unexpected_call(*args, **kwargs):
        pytest.fail("the answer key must be validated before setting up a model")

    monkeypatch.setattr("dokimi.scorecard.choice.LLMClient", unexpected_call)
    key = {"product": "Example", "owner_sources": ["https://example.org/docs?query=invalid"],
           "questions": [{"id": "install", "phrasings": ["Install Example"], "answer": "Use pip.",}]}
    scan = Scan(key, [], ("openai", "judge"), [], 0, {}, {}, 0, {})
    with pytest.raises(InputError, match="owner_sources"):
        scan.run_cells("install", "training", [("openai/answer", 1, 1)], None)


@pytest.mark.parametrize(("command", "status", "code"), [
    ([sys.executable, "-c", "from pathlib import Path; Path('visited').touch()"], "PASS", 0),
    ([sys.executable, "-c", "raise SystemExit(1)"], "FAIL", 1),
    ([sys.executable, "-c", "raise SystemExit(3)"], "INCONCLUSIVE", 3),
    ([sys.executable, "-c", "raise SystemExit(4)"], "INCONCLUSIVE", 3),
    (["no-command-at-this-path"], "INCONCLUSIVE", 3),
])
def test_recheck_runs_only_the_selected_finding(tmp_path, capsys, command, status, code):
    path = tmp_path / "findings.json"
    unexpected = [sys.executable, "-c", "from pathlib import Path; Path('unexpected').touch()"]
    save_artifact("findings", compile_findings(_observations(_observation(retest=command),
                                                           _observation("do-not-run", retest=unexpected))), path)
    command_line = ["recheck", finding_id("packaging-missing"), "--findings", str(path), "--cwd", str(tmp_path), "--json"]
    dry = parse_args([*command_line, "--dry-run"])
    dry.func(dry)
    assert json.loads(capsys.readouterr().out)["data"]["status"] == "DRY RUN"
    assert not (tmp_path / "visited").exists()
    args = parse_args(command_line)
    if code:
        with pytest.raises(SystemExit) as exc:
            args.func(args)
        assert exc.value.code == code
    else:
        args.func(args)
        assert (tmp_path / "visited").exists()
    assert not (tmp_path / "unexpected").exists()
    result = json.loads(capsys.readouterr().out)
    assert result["data"]["status"] == status
    if status == "INCONCLUSIVE":
        assert result["status"] == "partial"


def test_recheck_passes_each_requested_environment_variable(tmp_path, capsys, monkeypatch):
    """The AI-Ready recheck contract allows repeated --pass-env flags."""
    concept = next(concept for concept in cli_flags.CONCEPTS if concept.name == "findings")
    assert next(flag for flag in concept.canonical if flag.spelling == "--pass-env").repeatable
    monkeypatch.setenv("RECHECK_TEST_FIRST", "one")
    monkeypatch.setenv("RECHECK_TEST_SECOND", "two")
    monkeypatch.setenv("RECHECK_TEST_OTHER", "three")
    command = [sys.executable, "-c", "import os; assert (os.getenv('RECHECK_TEST_FIRST'), "
               "os.getenv('RECHECK_TEST_SECOND'), os.getenv('RECHECK_TEST_OTHER')) == ('one', 'two', None)"]
    path = tmp_path / "findings.json"
    save_artifact("findings", compile_findings(_observations(_observation(retest=command))), path)

    args = parse_args(["recheck", finding_id("packaging-missing"), "--findings", str(path),
                       "--pass-env", "RECHECK_TEST_FIRST", "--pass-env", "RECHECK_TEST_SECOND", "--json"])
    args.func(args)
    assert json.loads(capsys.readouterr().out)["data"]["status"] == "PASS"
