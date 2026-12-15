# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The release gate list (.github/release-gate.yml), its verdict and the release-pr decisions (docs/releasing.md)."""

from __future__ import annotations

import ast
import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest
import yaml

PROJECT = Path(__file__).resolve().parents[1]
ROOT = PROJECT.parent
sys.path.insert(0, str(PROJECT / "scripts"))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, PROJECT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


gate = _load("check_release_gate")
rpr = _load("release_pr")
CONFIG = gate.load(gate.CONFIG)


def test_the_repository_gate_list_matches_the_workflows():
    """Every workflow is in the gate or excluded with a reason, and gate.yml calls each gate one in release mode."""
    assert gate.check(CONFIG) == []


@pytest.fixture
def workflows(tmp_path):
    copy = tmp_path / "workflows"
    shutil.copytree(gate.WORKFLOWS, copy)
    return copy


def test_a_new_workflow_that_is_not_listed_fails(workflows):
    (workflows / "new.yml").write_text("name: new\non: [push]\njobs: {}\n", encoding="utf-8")
    assert gate.check(CONFIG, workflows) == [
        "new.yml is not in .github/release-gate.yml: add it as `gate`, or with the reason the release does not need it"]


def test_a_gate_workflow_without_the_release_input_or_the_call_fails(workflows):
    path = workflows / "fuzz.yml"
    path.write_text(path.read_text(encoding="utf-8").replace("      release:\n        type: boolean\n", "", 1),
                    encoding="utf-8")
    assert "fuzz.yml has no boolean `release` input under on.workflow_call" in gate.check(CONFIG, workflows)
    gate_file = workflows / "gate.yml"
    data = yaml.safe_load(gate_file.read_text(encoding="utf-8"))
    data["jobs"]["codeql"]["with"]["release"] = False
    del data["jobs"]["conda-forge"]
    gate_file.write_text(yaml.safe_dump(data), encoding="utf-8")
    problems = gate.check(CONFIG, workflows)
    assert "gate.yml calls codeql.yml without `release: true`" in problems
    assert "conda-forge.yml is `gate` but gate.yml does not call it" in problems


def test_stale_entries_and_reasonless_exclusions_fail(workflows):
    config = json.loads(json.dumps(CONFIG))
    config["workflows"]["gone.yml"] = "was removed"
    config["workflows"]["mutation.yml"] = ""
    config["skipped_in_release"]["ci.yml"]["no-such-job"] = "x"
    config["required"].append("Tests (py3.99)")
    problems = gate.check(config, workflows)
    assert ".github/release-gate.yml lists gone.yml, which does not exist" in problems
    assert "mutation.yml: give `gate` or the reason it is left out" in problems
    assert "skipped_in_release names ci.yml job no-such-job, which does not exist" in problems


def test_a_required_name_must_match_a_gate_job():
    config = json.loads(json.dumps(CONFIG))
    config["required"].append("Tests (py3.99x)")
    assert gate.check(config) == []  # the template "Tests (py…)" matches any leg
    config["required"].append("Nothing like it")
    assert gate.check(config) == ["required job 'Nothing like it' matches no job of a gate workflow"]


def test_name_patterns_follow_how_github_names_jobs():
    assert gate.name_pattern("t", {"name": "Tests (py${{ matrix.python-version }})"}).match("Tests (py3.11)")
    assert gate.name_pattern("benchmark", {}).match("benchmark")
    assert gate.name_pattern("self", {}).match("self (1, a)")
    assert not gate.name_pattern("self", {}).match("selfish")


REAL_RUNS = json.loads((PROJECT / "tests" / "data" / "release_gate_run_jobs.json").read_text(encoding="utf-8"))["runs"]


def _recorded_run() -> list[dict]:
    """The job names GitHub listed in real runs of each gate workflow, nested as release.yml calls gate.yml calls
    them, and cut at 100 characters as GitHub cuts a job name."""
    jobs = [{"name": "What this run does", "conclusion": "success"}, {"name": "gate / Last release", "conclusion": "success"}]
    for call, listed in REAL_RUNS.items():
        for job in listed:
            name = f"gate / {call} / {job['name'].removesuffix('...')}"
            jobs.append({"name": name if len(name) <= 100 else name[:97] + "...", "conclusion": job["conclusion"]})
    return jobs


def _passing_run(workflows: Path = gate.WORKFLOWS) -> list[dict]:
    """A release run: the recorded names plus a passing job for each gate job added since the recording."""
    jobs = _recorded_run()
    jobs += _added_since_recorded(jobs, workflows)
    jobs.append({"name": "gate / Release gate verdict", "conclusion": None})
    return jobs


def _added_since_recorded(jobs: list[dict], workflows: Path) -> list[dict]:
    """A passing job for each gate job, required name and computed leg the recorded runs lack: a job or eval task
    that lands on main after the fixture was recorded must not turn these tests red."""
    call = next(iter(gate.load(workflows / gate.GATE)["jobs"]))
    segments = [gate._segments(j["name"]) for j in jobs]
    added = []
    for job in gate.gate_jobs(CONFIG, workflows):
        if job.calls and not any(job.id in s[:-1] for s in segments):
            added.append(f"gate / {call} / {job.id} / build")
        elif not job.calls and not any(job.matches(s[-1]) for s in segments):
            name = gate.load(workflows / job.workflow)["jobs"][job.id].get("name")
            leaf = gate._EXPR.sub("x", name) if isinstance(name, str) else job.id
            assert job.matches(leaf), leaf
            added.append(f"gate / {call} / {leaf}")
    for name in [*CONFIG.get("required", []), *gate.computed_legs(CONFIG, workflows)]:
        if not any(s[-1] == name for s in segments):
            added.append(f"gate / {call} / {name}")
    return [{"name": name, "conclusion": "success"} for name in added]


def test_the_real_names_cover_every_gate_job_and_required_leg():
    """The fixture is the evidence the verdict reads names as GitHub writes them: a matrix suffix, a cut name."""
    names = {j["name"] for j in _passing_run()}
    assert any(n.endswith("Tests (seed) (1)") for n in names) and any(n.endswith("...") for n in names)
    assert any(" / self / repo validate" in n for n in names)


def test_the_verdict_reads_every_recorded_name_as_a_gate_job():
    """The fill above must not stand in for a name the verdict misreads: each recorded job that ran, a cut name
    included, is one of the gate's jobs as the verdict matches them."""
    jobs = gate.gate_jobs(CONFIG)
    unread = [j["name"] for j in _recorded_run()[2:] if j["conclusion"] != "skipped"
              and not any(g.calls and g.id in gate._segments(j["name"])[:-1] or not g.calls
                          and g.matches(gate._segments(j["name"])[-1]) for g in jobs)]
    assert unread == []


def test_a_run_where_everything_passed_passes():
    assert gate.verdict(CONFIG, _passing_run()) == []


def test_a_job_or_eval_task_added_after_the_recording_does_not_turn_the_tests_red(tmp_path):
    workflows = tmp_path / ".github" / "workflows"
    shutil.copytree(gate.WORKFLOWS, workflows)
    shutil.copytree(ROOT / ".agent-eval" / "tasks", tmp_path / ".agent-eval" / "tasks")
    ci = workflows / "ci.yml"
    data = yaml.safe_load(ci.read_text(encoding="utf-8"))
    data["jobs"]["formal-models"] = {"name": "Formal models (${{ inputs.release }})", "runs-on": "ubuntu-latest",
                                     "steps": [{"run": "true"}]}
    ci.write_text(yaml.safe_dump(data), encoding="utf-8")
    task = tmp_path / ".agent-eval" / "tasks" / "new-task"
    task.mkdir()
    (task / "task.json").write_text("{}", encoding="utf-8")
    jobs = _passing_run(workflows)
    assert gate.verdict(CONFIG, jobs, workflows) == []
    leaves = {gate._segments(j["name"])[-1] for j in jobs}
    assert {"Formal models (x)", "repo tasks check (new-task)"} <= leaves


def test_a_failed_or_skipped_gate_job_fails_the_verdict():
    jobs = _passing_run()
    jobs.append({"name": "gate / ci / Tests (py3.12)", "conclusion": "failure"})
    assert "gate / ci / Tests (py3.12): failure" in gate.verdict(CONFIG, jobs)
    skipped = [dict(j, conclusion="skipped") if j["name"].endswith("Tests (latest deps, py3.13)") else j
               for j in _passing_run()]
    problems = gate.verdict(CONFIG, skipped)
    assert "required job 'Tests (latest deps, py3.13)' did not run" in problems
    assert any(p.endswith("skipped, not success") for p in problems)


def test_a_failed_required_job_is_named_once():
    """The first gate run on a fork listed each failed job twice, as failed and as a required job not passed."""
    jobs = [dict(j, conclusion="failure") if j["name"].endswith("Tests (py3.11)") else j for j in _passing_run()]
    problems = gate.verdict(CONFIG, jobs)
    assert len(problems) == 1 and problems[0].endswith("Tests (py3.11): failure")


def test_a_matrix_leg_that_never_ran_fails_the_verdict():
    jobs = [j for j in _passing_run() if not j["name"].endswith("Tests (py3.11)")]
    assert "required job 'Tests (py3.11)' did not run" in gate.verdict(CONFIG, jobs)


TASKS = sorted(p.parent.name for p in (PROJECT.parent / ".agent-eval" / "tasks").glob("*/task.json"))


@pytest.mark.parametrize("task", TASKS)
def test_an_eval_task_that_never_ran_fails_the_verdict(task):
    """The task matrix is computed in the run; each task the release checks is required, from the task files."""
    jobs = [j for j in _passing_run() if not j["name"].endswith(f"repo tasks check ({task})")]
    assert gate.verdict(CONFIG, jobs) == [f"required job 'repo tasks check ({task})' did not run"]


def test_every_eval_task_is_a_computed_leg():
    assert len(TASKS) > 1
    assert gate.computed_legs(CONFIG) == [f"repo tasks check ({task})" for task in TASKS]


def test_a_computed_leg_entry_that_finds_nothing_fails_the_check():
    config = {**CONFIG, "computed_legs": {"repo tasks check": "no/such/*/task.json", "Nothing like it": "*.md"}}
    assert gate.check(config) == [
        "computed_legs 'repo tasks check': no/such/*/task.json finds no file, so no leg would be required",
        "computed_legs names 'Nothing like it', which matches no job of a gate workflow"]


def test_jobs_outside_the_gate_do_not_decide_its_verdict():
    """release.yml's readiness shares the run; its failure is its own, reported by release.yml, not the gate's."""
    assert gate.verdict(CONFIG, _passing_run() + [{"name": "Release readiness", "conclusion": "failure"}]) == []


def test_a_skipped_in_release_job_may_skip():
    jobs = _passing_run() + [{"name": "gate / docs / Deploy to GitHub Pages", "conclusion": "skipped"},
                             {"name": "gate / ci / Mutation of changed lines", "conclusion": "skipped"}]
    assert gate.verdict(CONFIG, jobs) == []


def test_the_gate_check_runs_in_ci_and_the_verdict_in_gate_yml():
    ci = (gate.WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    assert "python scripts/check_release_gate.py check" in ci
    gate_yml = (gate.WORKFLOWS / "gate.yml").read_text(encoding="utf-8")
    assert "scripts/check_release_gate.py verdict" in gate_yml and gate.VERDICT_JOB in gate_yml


def test_no_test_reads_a_changelog_fragment_by_name():
    """The first release dry run failed every test suite on one test that opened a fragment by its file name:
    preparing a release deletes every fragment, so such a test passes on each PR and breaks only the release.
    A test reads an entry wherever it is (a fragment or CHANGELOG.md), as test_description_when_cues does."""
    import io
    import re
    import tokenize

    fragment_name = re.compile(r"\d{8}_?\d{6}_[\w.-]+\.md")
    found = []
    for path in sorted((PROJECT / "tests").rglob("*.py")):
        tokens = tokenize.generate_tokens(io.StringIO(path.read_text(encoding="utf-8")).readline)
        found += [f"{path.relative_to(PROJECT)}:{tok.start[0]}" for tok in tokens
                  if tok.type == tokenize.STRING and fragment_name.search(tok.string)]
    assert found == []


# release_pr.decide


def _state(**over):
    base = {"today": "2026-12-14", "event": "schedule", "interval_days": 14, "fragments": 5,
            "last_release": "2026-11-11T03:57:29Z", "last_skip": None, "open_prs": []}
    return {**base, **over}


def _pr(**over):
    base = {"number": 7, "title": "release: 0.3.0", "headRefName": "release/next", "labels": ["release"],
            "createdAt": "2026-12-14T07:30:00Z", "reviewDecision": "", "isOurs": True, "reminded": False,
            "missing_fragments": 0}
    return {**base, **over}


@pytest.mark.parametrize("state, action", [
    (_state(), "open"),
    (_state(last_release="2026-12-10T00:00:00Z"), "wait"),
    (_state(last_release="2026-11-30T00:00:00Z"), "open"),
    (_state(last_release="2026-11-01T00:00:00Z", last_skip="2026-12-07T00:00:00Z"), "wait"),
    (_state(fragments=0), "wait"),
    (_state(last_release="2026-12-13T00:00:00Z", event="workflow_dispatch"), "open"),
    (_state(last_release=None), "open"),
])
def test_when_a_release_pr_opens(state, action):
    assert rpr.decide(state)["action"] == action


def test_there_is_only_ever_one_release_pr():
    ours = _state(open_prs=[_pr(missing_fragments=2)])
    assert rpr.decide(ours)["action"] == "refresh"
    assert rpr.decide(_state(open_prs=[_pr()]))["action"] == "wait"   # holds every note: no daily force-push
    edited = _state(open_prs=[_pr(missing_fragments=2, edited=True)])
    assert rpr.decide(edited)["action"] == "nudge"   # a person trimmed the notes: never overwritten
    by_hand = _state(open_prs=[_pr(headRefName="someone:release-0.3.0", isOurs=False, labels=[])])
    assert rpr.decide(by_hand)["action"] == "wait"
    behind = _state(open_prs=[_pr(headRefName="x", isOurs=False, labels=[], missing_fragments=3)])
    assert rpr.decide(behind)["action"] == "nudge"
    two = _state(open_prs=[_pr(), _pr(number=8, headRefName="y", isOurs=False)])
    assert rpr.decide(two)["action"] == "wait" and "#7, #8" in rpr.decide(two)["why"]
    other = _state(open_prs=[_pr(title="fix: thing", headRefName="x", labels=[], isOurs=False)])
    assert rpr.decide(other)["action"] == "open"


def test_a_note_merged_on_main_refreshes_the_open_release_pr_and_opens_none():
    """release-pr.yml runs on a push of a fragment: the release PR is rebuilt, so its checks see the fragment."""
    on = yaml.safe_load((gate.WORKFLOWS / "release-pr.yml").read_text(encoding="utf-8"))[True]
    assert on["push"] == {"branches": ["main"], "paths": ["dokimi/changelog.d/**"]}
    assert rpr.decide(_state(event="push", open_prs=[_pr(missing_fragments=1)]))["action"] == "refresh"
    behind = _pr(headRefName="x", isOurs=False, labels=[], missing_fragments=1)
    assert rpr.decide(_state(event="push", open_prs=[behind]))["action"] == "nudge"
    assert rpr.decide(_state(event="push", last_release=None))["action"] == "wait"


@pytest.mark.parametrize("event, tag, release, group", [
    ("push", "", None, "release-main"),
    ("workflow_dispatch", "", True, "release-main"),
    ("workflow_dispatch", "", False, "release-42"),
    ("release", "v0.3.0", None, "release-v0.3.0"),
])
def test_runs_that_release_mains_version_wait_for_each_other(event, tag, release, group):
    """Two pushes before the tag share one group, so the second run finds the tag and releases nothing."""
    text = yaml.safe_load((gate.WORKFLOWS / "release.yml").read_text(encoding="utf-8"))["concurrency"]["group"]
    assert _expression(text, {"github.event.release.tag_name": tag, "github.event_name": event,
                              "inputs.release": release, "github.run_id": 42}) == group


@pytest.mark.parametrize("workflow, ref, group, cancel", [
    ("release-gate", "refs/heads/release/next", "release-gate-refs/heads/release/next", True),
    ("release", "refs/heads/main", "release-gate-42", False),
])
def test_a_gate_dry_run_replaces_the_older_one_and_a_release_gate_is_never_cancelled(workflow, ref, group, cancel):
    """Each note merged on main dispatches a dry run on release/next; called from release.yml the gate runs alone."""
    data = yaml.safe_load((gate.WORKFLOWS / gate.GATE).read_text(encoding="utf-8"))
    names = {"github.workflow": workflow, "github.ref": ref, "github.run_id": 42}
    assert data["name"] == "release-gate"
    assert _expression(data["concurrency"]["group"], names) == group
    assert _expression(data["concurrency"]["cancel-in-progress"], names) == str(cancel).lower()


def _expression(text: str, names: dict) -> str:
    """``text`` with its one ``${{ }}`` expression evaluated, || and && returning an operand as GitHub's do."""
    if not isinstance(text, str) or "${{" not in text:
        return str(text).lower() if isinstance(text, bool) else str(text)
    expr = text.split("${{")[1].split("}}")[0].replace("||", " or ").replace("&&", " and ")
    values = {}
    for i, github in enumerate(sorted(names, key=len, reverse=True)):
        expr, values[f"n{i}"] = expr.replace(github, f"n{i}"), names[github]
    result = _value(ast.parse(expr.strip(), mode="eval").body, values)
    return text.split("${{")[0] + (str(result).lower() if isinstance(result, bool) else str(result))


def _value(node, names: dict):
    if isinstance(node, ast.BoolOp):
        result = _value(node.values[0], names)
        for operand in node.values[1:]:
            if bool(result) == isinstance(node.op, ast.Or):
                break
            result = _value(operand, names)
        return result
    if isinstance(node, ast.Compare):
        return _value(node.left, names) == _value(node.comparators[0], names)
    return names[node.id] if isinstance(node, ast.Name) else node.value


def test_reminders_after_three_working_days_and_overdue_after_a_cycle():
    friday_open = _pr(createdAt="2026-12-11T07:30:00Z")
    assert "remind" not in rpr.decide(_state(today="2026-12-15", open_prs=[friday_open]))   # Mon, Tue: 2 days
    assert rpr.decide(_state(today="2026-12-16", open_prs=[friday_open]))["remind"] is True
    assert "remind" not in rpr.decide(_state(today="2026-12-16", open_prs=[dict(friday_open, reminded=True)]))
    assert "remind" not in rpr.decide(_state(today="2026-12-16", open_prs=[dict(friday_open, reviewDecision="APPROVED")]))
    assert rpr.decide(_state(today="2026-12-25", open_prs=[friday_open]))["overdue"] is True
    labelled = dict(friday_open, labels=["release", "release-overdue"])
    assert "overdue" not in rpr.decide(_state(today="2026-12-25", open_prs=[labelled]))


def test_the_pr_body_holds_counts_not_the_notes():
    summary = {"version": "0.3.0", "previous": "0.2.0", "bump": "9 Removed", "counts": {"Fixed": 535, "Removed": 9},
               "form": 3, "characters": 79_893, "budget": 100_000, "entries_without_lead_in": 61, "problems": []}
    text = rpr.body(summary, "https://example.test/gate")
    assert "| Fixed | 535 |" in text and "form 3 of 4, 79,893 of 100,000" in text and len(text) < 65_536
    assert "Problems" not in text
    assert "- late note" in rpr.body({**summary, "form": None, "problems": ["late note"]}, "")



# release_pr.gather: the state, from GitHub through gh


def _fake_gh(release_pr_files: int, authors: list[str], reminded: bool):
    """gh as the release-pr workflow calls it, for one release PR (#7) and one other PR (#8)."""
    calls: list[list[str]] = []
    prs = [{"number": 7, "title": "release: 0.3.0", "headRefName": "release/next",
            "headRepositoryOwner": {"login": "intel"}, "labels": [{"name": "release"}],
            "createdAt": "2026-12-14T07:30:00Z", "reviewDecision": ""},
           {"number": 8, "title": "fix: x", "headRefName": "fix-x", "headRepositoryOwner": {"login": "someone"},
            "labels": [], "createdAt": "2026-12-14T07:30:00Z", "reviewDecision": ""}]

    def gh(args: list[str]) -> str:
        calls.append(args)
        joined = " ".join(args)
        if args[:2] == ["pr", "list"] and "open" in args:
            assert "commits" not in joined and "files" not in joined   # the light query: no GraphQL node budget
            return json.dumps(prs)
        if "pulls/7/files" in joined:
            return "".join(f"dokimi/changelog.d/f{i}.md\n" for i in range(release_pr_files))
        if "pulls/7/commits" in joined:
            return "".join(f"{a}\n" for a in authors)
        if "issues/7/comments" in joined:
            return "123\n" if reminded else ""
        if args[:2] == ["release", "list"]:
            return "2026-11-11T03:57:29Z\n"
        if args[:2] == ["pr", "list"]:
            return ""
        raise AssertionError(f"unexpected gh call: {args}")

    return gh, calls


def _fragments(tmp_path: Path, count: int) -> Path:
    d = tmp_path / "changelog.d"
    d.mkdir()
    (d / "README.md").write_text("# fragments\n", encoding="utf-8")
    for i in range(count):
        (d / f"f{i}.md").write_text(f"### Fixed\n\n- **Fix {i}.** Text.\n", encoding="utf-8")
    return d


def test_the_state_reads_every_deleted_fragment_of_the_release_pr(tmp_path):
    """The first fork run failed on GraphQL's node budget, and one query lists 100 files: a release PR deletes
    hundreds of fragments, so its files come page by page from the REST API and no other PR's are read."""
    from datetime import date

    gh, calls = _fake_gh(650, ["dokimi-release[bot]"], reminded=False)
    state = rpr.gather("intel/dokimi", "schedule", date(2026, 12, 14), _fragments(tmp_path, 652),
                       bot="dokimi-release[bot]", gh=gh)
    pr7, pr8 = state["open_prs"]
    assert pr7["isOurs"] and not pr7["edited"] and not pr7["reminded"] and pr7["missing_fragments"] == 2
    assert "missing_fragments" not in pr8 and not any("pulls/8" in " ".join(c) for c in calls)
    assert all("--paginate" in c for c in calls if c[0] == "api")
    assert state["fragments"] == 652 and state["last_release"] == "2026-11-11T03:57:29Z" and state["last_skip"] is None
    assert rpr.decide(state)["action"] == "refresh"


def test_a_persons_commit_or_a_reminder_on_the_release_pr_is_seen(tmp_path):
    from datetime import date

    gh, _ = _fake_gh(1, ["dokimi-release[bot]", "maintainer"], reminded=True)
    state = rpr.gather("intel/dokimi", "schedule", date(2026, 12, 14), _fragments(tmp_path, 1),
                       bot="dokimi-release[bot]", gh=gh)
    assert state["open_prs"][0]["edited"] and state["open_prs"][0]["reminded"]


# Review of the release gate PR: each case a reviewer showed could slip through


def test_a_literal_exclude_drops_its_leg_and_an_event_keyed_one_drops_none():
    job = {"name": "Tests (py${{ matrix.python-version }})", "strategy": {"matrix": {
        "python-version": ["3.12", "3.13", "3.14"],
        "exclude": [{"python-version": "3.12"},
                    {"python-version": "${{ github.event_name == 'pull_request' && '3.13' || 'none' }}"}]}}}
    assert gate.static_legs("t", job) == ["Tests (py3.13)", "Tests (py3.14)"]


def test_every_written_out_matrix_leg_must_be_required():
    """The four seed legs were not in `required`, so one passing leg stood for a leg that never ran."""
    config = json.loads(json.dumps(CONFIG))
    config["required"].remove("Tests (seed) (4)")
    assert gate.check(config) == ["ci.yml test-seeds: matrix leg 'Tests (seed) (4)' is not in `required`"]


def test_matrix_legs_are_named_as_github_names_them():
    ci = gate.load(gate.WORKFLOWS / "ci.yml")["jobs"]
    assert gate.static_legs("test", ci["test"]) == [f"Tests (py3.{n})" for n in (11, 12, 13, 14)]
    assert len(gate.static_legs("extras-smoke", ci["extras-smoke"])) == 5
    assert gate.static_legs("extras-smoke", ci["extras-smoke"])[1] == "Extra installs (ocr, docling)"
    intel = gate.load(gate.WORKFLOWS / "intel-ci.yml")["jobs"]
    assert gate.static_legs("build", intel["build"]) is None   # computed by an earlier job: listed by hand


def test_a_called_workflows_skipped_job_is_not_hidden_by_a_passing_sibling():
    """repo-eval-self calls repo-eval.yml: its validate passing must not stand for a skipped scan."""
    jobs = [dict(j, conclusion="skipped") if j["name"].endswith(" / self / repo scan") else j for j in _passing_run()]
    assert any("repo scan: skipped, not success" in p for p in gate.verdict(CONFIG, jobs))
    gone = [j for j in _passing_run() if not j["name"].endswith(" / self / repo scan")]
    assert "repo-eval.yml scan: did not run" in gate.verdict(CONFIG, gone)


def test_a_rerun_of_failed_jobs_is_read_with_the_jobs_it_kept():
    """"Re-run failed jobs" puts only the failed job in attempt 2; attempt 1 holds the rest."""
    jobs = [dict(j, run_attempt=1) for j in _passing_run()]
    failed = next(j for j in jobs if j["name"].endswith("Tests (py3.12)"))
    failed["conclusion"] = "failure"
    assert gate.verdict(CONFIG, jobs) == [f"{failed['name']}: failure"]
    assert gate.verdict(CONFIG, jobs + [dict(failed, conclusion="success", run_attempt=2)]) == []


def test_the_gate_reads_every_attempt_and_skips_the_releases_own_tag():
    gate_yml = (gate.WORKFLOWS / "gate.yml").read_text(encoding="utf-8")
    assert "filter=all" in gate_yml and "run_attempt" in gate_yml
    assert "git tag --points-at HEAD" in gate_yml and "--exclude" in gate_yml


def _git(path: Path, *args: str) -> None:
    import subprocess

    subprocess.run(["git", *args], cwd=path, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@example.test", "PATH": __import__("os").environ["PATH"]})


def test_a_hand_published_release_is_checked_against_the_release_before_it(tmp_path):
    """With HEAD tagged v0.2.1, the version check compared 0.2.1 with itself and passed a Changed entry."""
    import release_notes

    check_release = _load("check_release")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "a")
    _git(tmp_path, "tag", "v0.2.0")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "b")
    _git(tmp_path, "tag", "v0.2.1")
    released = check_release._last_release("0.2.1", tmp_path)
    assert released == "0.2.0"
    problems = check_release._bump_problems("0.2.1", released, {"Changed": 1}, release_notes)
    assert problems and "after v0.2.0: 0.3.0" in problems[0]


@pytest.mark.parametrize("line, stale", [
    ("On the 0.2.0 release this flag is `--output-dir`; `--out-dir` needs a source checkout of main.", True),
    ("| Output flags, #591 (merged): merged on main, not in 0.2.0 |", True),
    ("until a release after 0.2.0 ships that flag, install from a source checkout.", True),
    ("`--out` needs a source checkout of main.", True),
    ("0.2.0 and earlier spell this flag `--output-dir`.", False),
    ("Output flags, #591: merged after 0.2.0, on main.", True),
    ("Output flags, #591: merged after 0.2.0.", False),
    ("Available on main: the identifier checks.", False),
    ("Pinned to SkillOpt 10.2.0 on main.", False),
])
def test_a_release_stops_on_docs_that_set_main_against_the_last_release(tmp_path, line, stale):
    """Wording true only until this release ships: the release PR names each line, to be said by release instead."""
    check_release = _load("check_release")
    (tmp_path / "dokimi" / "docs" / "start").mkdir(parents=True)
    (tmp_path / "dokimi" / "docs" / "start" / "guide.md").write_text(f"# Guide\n\n{line}\n", encoding="utf-8")
    (tmp_path / "dokimi" / "docs" / "releasing.md").write_text("main has 0.2.0's version until a release\n",
                                                                encoding="utf-8")
    found = check_release._stale_docs("0.2.0", tmp_path / "dokimi")
    assert found == (["dokimi/docs/start/guide.md:3 sets main against v0.2.0, which this release makes untrue: "
                      "say which release has the change (docs/releasing.md)"] if stale else [])


def test_reopening_a_blocked_release_refuses_text_it_cannot_carry(tmp_path):
    """A section's text above its first category has no place in a fragment: stop before either file changes."""
    prepare = _load("prepare_release")
    (tmp_path / "changelog.d").mkdir()
    changelog = ("# Changelog\n\n<a id='changelog-0.2.1'></a>\n## [0.2.1] — 2026-12-01\n\n"
                 "Migration: back up the database first.\n\n### Changed\n\n- **A.** B.\n\n"
                 "<a id='changelog-0.2.0'></a>\n## [0.2.0] — 2026-11-11\n\n### Fixed\n\n- **C.** D.\n")
    (tmp_path / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    with pytest.raises(ValueError, match="text above its first category"):
        prepare.reopen("0.2.1", tmp_path)
    assert (tmp_path / "CHANGELOG.md").read_text(encoding="utf-8") == changelog
    assert list((tmp_path / "changelog.d").iterdir()) == []
    plain = changelog.replace("Migration: back up the database first.\n\n", "")
    (tmp_path / "CHANGELOG.md").write_text(plain, encoding="utf-8")
    prepare.reopen("0.2.1", tmp_path)
    assert "0.2.1" not in (tmp_path / "CHANGELOG.md").read_text(encoding="utf-8")
    (fragment,) = (tmp_path / "changelog.d").glob("*.md")
    assert "- **A.** B." in fragment.read_text(encoding="utf-8")


def test_an_amended_release_commit_is_a_persons_edit(tmp_path):
    """`git commit --amend` keeps the App as author and makes the person the committer."""
    from datetime import date

    gh, calls = _fake_gh(1, ["dokimi-release[bot]", "maintainer"], reminded=False)   # author, then committer
    state = rpr.gather("intel/dokimi", "schedule", date(2026, 12, 14), _fragments(tmp_path, 2),
                       bot="dokimi-release[bot]", gh=gh)
    assert state["open_prs"][0]["edited"]
    (commits,) = [c for c in calls if "pulls/7/commits" in " ".join(c)]
    assert ".committer.login" in commits[-1] and ".author.login" in commits[-1]


def test_a_refresh_pushes_only_over_the_commit_it_read():
    action = rpr.decide(_state(open_prs=[_pr(missing_fragments=2, headRefOid="abc123")]))
    assert action["action"] == "refresh" and action["head"] == "abc123"
    flow = (gate.WORKFLOWS / "release-pr.yml").read_text(encoding="utf-8")
    assert "headRefOid" in rpr.LIGHT_FIELDS
    assert "prepare_release.py --notes-out notes.md --summary-out summary.json\\` again" in flow


def test_readiness_fails_when_pypi_or_the_issue_list_gives_no_answer():
    flow = (gate.WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    assert "*) fail \"PyPI did not say" in flow and "could not list the open release-blocker issues" in flow
    assert "|| blockers=" not in flow


@pytest.mark.parametrize("title, tags, outcome", [
    ("Release v0.3.0 is blocked", {"v0.2.0"}, "released"),           # this release's own issue, before its tag
    ("Release v0.3.0 is blocked", {"v0.2.0", "v0.3.0"}, "released"),  # and in the publish run, after it
    ("Release v0.2.1 is blocked", {"v0.2.0"}, "folded"),             # untagged: its notes are in this release
    ("Release v0.2.1 is blocked", {"v0.2.0", "v0.2.1"}, "blocks"),   # released yet still open: a person decides
    ("Release v0.4.0 is blocked", {"v0.2.0"}, "blocks"),             # newer and untagged: not in this release
    ("Release v0.10.0 is blocked", {"v0.2.0"}, "blocks"),            # compared as numbers, not as text
    ("Wheels miss a file", {"v0.2.0"}, "blocks"),
    ("Release v0.3.0 is blocked again", {"v0.2.0"}, "blocks"),
])
def test_which_release_blocker_issues_stop_a_release(title, tags, outcome):
    blocking, close = rpr.blockers([{"number": 5, "title": title}], "0.3.0", tags)
    assert (blocking, close) == (([f"#5 {title}"], []) if outcome == "blocks" else ([], [(5, outcome)]))


def test_the_release_jobs_after_build_survive_a_skip_up_their_chain():
    """A skipped need anywhere above (evidence in release mode, gate in publish mode, pypi when off) skips a job
    whose condition has no status function, so each one names its needs' results itself."""
    jobs = yaml.safe_load((gate.WORKFLOWS / "release.yml").read_text(encoding="utf-8"))["jobs"]
    for name in ("build", "create-release", "attach", "pypi", "close-blocker"):
        assert jobs[name]["if"].lstrip("${ ").startswith("!cancelled()"), name
    close = jobs["close-blocker"]
    assert "needs.pypi.result == 'skipped'" in close["if"]
    assert "release_pr.py blockers" in close["steps"][-1]["run"] and "--show close" in close["steps"][-1]["run"]


def test_a_cut_name_repeated_in_one_attempt_keeps_both_results():
    jobs = [{"name": "a...", "conclusion": "success", "run_attempt": 1},
            {"name": "a...", "conclusion": "failure", "run_attempt": 1},
            {"name": "b", "conclusion": "failure", "run_attempt": 1},
            {"name": "b", "conclusion": "success", "run_attempt": 2}]
    assert [j["conclusion"] for j in gate.latest_attempt(jobs)] == ["success", "failure", "success"]


@pytest.mark.parametrize("release_base, code", [("", 0), ("v0.2.0", 1)])
def test_a_cli_comparison_that_cannot_run_fails_only_the_release_gate(tmp_path, release_base, code):
    """On a PR a dump that raises reports "error" and passes; in the release gate (a base tag) it fails the job."""
    import re
    import subprocess

    flow = yaml.safe_load((gate.WORKFLOWS / "cli-interface.yml").read_text(encoding="utf-8"))
    step = next(s for s in flow["jobs"]["cli-surface"]["steps"] if s.get("name") == "Dump and diff the CLI surface")
    function = re.search(r"^ *report_error\(\) \{\n.*?^ *\}$", step["run"], re.MULTILINE | re.DOTALL).group(0)
    env = {"PATH": "/usr/bin:/bin", "RELEASE_BASE": release_base, "out": str(tmp_path),
           "GITHUB_OUTPUT": str(tmp_path / "output"), "GITHUB_STEP_SUMMARY": str(tmp_path / "summary")}
    done = subprocess.run(["bash", "-c", f"{function}\nreport_error"], env=env, capture_output=True, text=True)
    assert done.returncode == code
    assert "changed=error" in (tmp_path / "output").read_text(encoding="utf-8")


def _run_push_step(tmp_path: Path, head: str, decided: str) -> tuple[int, str]:
    """Run release-pr.yml's push step against a local bare remote, with ``gh`` answering the user id and how many
    closed release PRs had the branch's head; return its exit code and the remote's release/next."""
    import subprocess

    step = next(s for s in yaml.safe_load((gate.WORKFLOWS / "release-pr.yml").read_text(encoding="utf-8"))["jobs"]
                ["release-pr"]["steps"] if s.get("name") == "Push the release branch")
    remote, work = tmp_path / "remote.git", tmp_path / "work"
    script = step["run"].replace('remote="https://x-access-token:${GH_TOKEN}@github.com/${GH_REPO}.git"',
                                 f'remote="{remote}"')
    stub = tmp_path / "bin"
    stub.mkdir(exist_ok=True)
    (stub / "gh").write_text('#!/bin/sh\ncase "$1" in api) echo 42;; pr) echo "$DECIDED";; esac\n', encoding="utf-8")
    (stub / "gh").chmod(0o755)
    (work / "dokimi" / "CHANGELOG.md").write_text("release notes\n", encoding="utf-8")
    env = {"PATH": f"{stub}:/usr/bin:/bin", "HOME": str(tmp_path), "APP_SLUG": "release-app", "VERSION": "0.3.0",
           "HEAD": head, "DECIDED": decided, "GIT_CONFIG_GLOBAL": "/dev/null"}
    done = subprocess.run(["bash", "-e", "-c", script], cwd=work / "dokimi", env=env, capture_output=True, text=True)
    branch = subprocess.run(["git", "rev-parse", "--verify", "-q", "release/next"], cwd=remote,
                            capture_output=True, text=True).stdout.strip()
    return done.returncode, branch


def _release_repo(tmp_path: Path, branch_by: str | None) -> str:
    """A remote with main and, when ``branch_by`` names an email, a release/next commit by it; the work clone is on
    a branch from main. Return release/next's commit, or ""."""
    remote, work = tmp_path / "remote.git", tmp_path / "work"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    _git(tmp_path, "clone", "-q", str(remote), str(work))
    (work / "dokimi").mkdir()
    (work / "dokimi" / "CHANGELOG.md").write_text("old\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "main")
    _git(work, "push", "-q", "origin", "HEAD:main")
    _git(work, "fetch", "-q", "origin")
    if branch_by is None:
        return ""
    (work / "dokimi" / "CHANGELOG.md").write_text("edited\n", encoding="utf-8")
    _git_out(work, "commit", "-q", "-am", "edit", email=branch_by)
    _git(work, "push", "-q", "origin", "HEAD:release/next")
    sha = _git_out(work, "rev-parse", "HEAD")
    _git(work, "reset", "-q", "--hard", "origin/main")
    return sha


def _git_out(path: Path, *args: str, email: str = "t@example.test") -> str:
    import os
    import subprocess

    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": email}
    return subprocess.run(["git", *args], cwd=path, check=True, capture_output=True, text=True, env=env).stdout.strip()


BOT = "42+release-app[bot]@users.noreply.github.com"


@pytest.mark.parametrize("branch_by, decided, replaced", [
    (None, "0", True),                    # no branch: created, and only where none exists
    (BOT, "0", True),                     # a left-over branch the App wrote alone
    ("someone@example.test", "1", True),  # a person's commits a closed or merged release PR decided on
    ("someone@example.test", "0", False),  # a person's commits nobody decided on: the run stops
])
def test_opening_the_release_pr_replaces_only_a_branch_nobody_would_lose(tmp_path, branch_by, decided, replaced):
    before = _release_repo(tmp_path, branch_by)
    code, after = _run_push_step(tmp_path, "", decided)
    assert (code == 0) is replaced
    assert (after != before) is replaced and bool(after)


def test_a_refresh_stops_when_someone_pushed_after_the_decision(tmp_path):
    pushed = _release_repo(tmp_path, "someone@example.test")
    code, after = _run_push_step(tmp_path, "0" * 40, "0")   # the decision read another commit
    assert code != 0 and after == pushed


def _run_report_step(tmp_path: Path, mode: str, open_issue: str) -> str:
    """Run release.yml's blocked-release report with ``gh`` recording its calls; return what it was asked to post."""
    import subprocess

    step = yaml.safe_load((gate.WORKFLOWS / "release.yml").read_text(encoding="utf-8"))["jobs"]["report"]["steps"][0]
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "gh").write_text('#!/bin/sh\nif [ "$1 $2" = "issue list" ]; then echo "$OPEN"; exit 0; fi\n'
                             'printf "%s\\n" "$*" >> "$CALLS"\n', encoding="utf-8")
    (stub / "gh").chmod(0o755)
    calls = tmp_path / "calls"
    env = {"PATH": f"{stub}:/usr/bin:/bin", "MODE": mode, "VERSION": "0.3.0", "RUN_URL": "https://run/1",
           "RESULTS": "attach failure", "OPEN": open_issue, "CALLS": str(calls)}
    subprocess.run(["bash", "-e", "-c", step["run"]], env=env, check=True, capture_output=True, text=True)
    return "\n".join(line for line in calls.read_text(encoding="utf-8").splitlines() if not line.startswith("label"))


@pytest.mark.parametrize("open_issue", ["", "7"])
def test_a_failed_publish_points_at_re_running_its_failed_jobs(tmp_path, open_issue):
    """After the tag, the dispatch refuses the version: the issue, or the comment on one already open, says so."""
    posted = _run_report_step(tmp_path, "publish", open_issue)
    assert "Re-run failed jobs" in posted and "tag" in posted
    assert ("issue comment 7" if open_issue else "issue create") in posted


def test_a_failed_release_points_at_the_dispatch(tmp_path):
    posted = _run_report_step(tmp_path, "release", "")
    assert "issue create" in posted and "ticked" in posted and "Re-run failed jobs" not in posted


def _release_step(job: str, name: str | None = None) -> str:
    steps = yaml.safe_load((gate.WORKFLOWS / "release.yml").read_text(encoding="utf-8"))["jobs"][job]["steps"]
    return next(st["run"] for st in steps if "run" in st and (name is None or st.get("name") == name))


@pytest.mark.parametrize(("repo", "event", "release", "expected"), [
    ("intel/dokimi", "workflow_dispatch", "true", "mode=release"),
    ("someone/dokimi", "workflow_dispatch", "true", None),            # refused: a fork never releases
    ("someone/dokimi", "workflow_dispatch", "false", "mode=dry-run"),
    ("intel/dokimi", "release", "", "mode=publish"),
    ("someone/dokimi", "release", "", "mode=dry-run"),                # a fork's Release is only checked
])
def test_only_intel_dokimi_releases_or_publishes(tmp_path, repo, event, release, expected):
    import subprocess

    work = tmp_path / "dokimi"
    work.mkdir()
    (work / "pyproject.toml").write_text('[project]\nversion = "0.3.0"\n', encoding="utf-8")
    _git(work, "init", "-q")
    out = tmp_path / "out"
    env = {"PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin", "EVENT": event, "TAG": "v0.3.0", "REPO": repo,
           "REF": "refs/heads/main", "RELEASE": release, "GITHUB_OUTPUT": str(out),
           "GITHUB_STEP_SUMMARY": str(tmp_path / "summary")}
    script = _release_step("plan").replace("python -c", f"{shutil.which('python') or sys.executable} -c")
    done = subprocess.run(["bash", "-e", "-c", script], cwd=work, env=env, capture_output=True, text=True)
    if expected is None:
        assert done.returncode == 1 and "intel/dokimi only" in done.stdout
    else:
        assert done.returncode == 0, done.stdout + done.stderr
        assert expected in out.read_text(encoding="utf-8")


def test_readiness_goes_on_when_pypi_cannot_be_reached(tmp_path):
    """curl exits 6 on a DNS failure; the step must still reach the blocker-issue check and list both findings."""
    import subprocess

    stub = tmp_path / "bin"
    stub.mkdir()
    for tool, body in {"curl": "printf 000; exit 6", "gh": "exit 1", "python": "exit 0", "git": "exit 0"}.items():
        (stub / tool).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (stub / tool).chmod(0o755)
    summary = tmp_path / "summary"
    env = {"PATH": f"{stub}:/usr/bin:/bin", "MODE": "release", "VERSION": "0.3.0", "REPO": "intel/dokimi",
           "RUNNER_TEMP": str(tmp_path), "GITHUB_STEP_SUMMARY": str(summary)}
    done = subprocess.run(["bash", "-e", "-c", _release_step("readiness", "Check")], env=env, capture_output=True,
                          text=True)
    text = summary.read_text(encoding="utf-8")
    assert done.returncode == 1
    assert "HTTP 000" in text and "could not list the open release-blocker issues" in text


@pytest.mark.parametrize(("title", "stops"), [
    ("Do not release until the judge fix lands", True),
    ("Release v0.3.0 is blocked", False),             # this version's own failed run: retried, not a blocker
])
def test_an_open_release_blocker_issue_stops_the_release(tmp_path, title, stops):
    import subprocess

    stub = tmp_path / "bin"
    stub.mkdir()
    issues = tmp_path / "listed.json"
    issues.write_text(json.dumps([{"number": 7, "title": title}]), encoding="utf-8")
    python = f'case "$1" in scripts/release_pr.py) exec "{sys.executable}" "$@";; esac; exit 0'
    for tool, body in {"curl": "printf 404", "gh": f"cat '{issues}'", "python": python, "git": "exit 0"}.items():
        (stub / tool).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (stub / tool).chmod(0o755)
    summary = tmp_path / "summary"
    env = {"PATH": f"{stub}:/usr/bin:/bin", "MODE": "release", "VERSION": "0.3.0", "REPO": "intel/dokimi",
           "RUNNER_TEMP": str(tmp_path), "GITHUB_STEP_SUMMARY": str(summary)}
    done = subprocess.run(["bash", "-e", "-c", _release_step("readiness", "Check")], cwd=PROJECT, env=env,
                          capture_output=True, text=True)
    text = summary.read_text(encoding="utf-8")
    assert done.returncode == (1 if stops else 0), done.stdout + done.stderr
    assert ("open release-blocker issues: #7" in text) is stops
