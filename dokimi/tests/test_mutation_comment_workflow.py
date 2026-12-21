# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The surviving-mutants PR comment: ci.yml's mutation-diff job uploads it, cli-interface-comment.yml posts it.

The poster's script runs under node with the fake GitHub client of test_cli_interface_comment_workflow.py,
fed good and hostile mutation results; the job that runs PR code is checked to hold no write token.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.test_cli_interface_comment_workflow import SHA, _bodies, _names, _run

CI = Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml"
MARKER = "<!-- mutation-survivors -->"
COUNTS = {"killed": 4, "timeout": 0, "error": 0, "survived": 1, "waived": 1, "inconclusive": 0, "not run": 0}
SURVIVOR = {"path": "dokimi/dokimi/x.py", "line": 12, "op": "flip-compare", "original": "a == b",
            "replacement": "a != b", "tests_run": 3, "gated": False}
WAIVED = {"path": "dokimi/dokimi/x.py", "line": 20, "op": "bump-int", "original": "1", "replacement": "2",
          "reason": "only the sign is read"}
OLD = [{"id": 99, "user": {"login": "github-actions[bot]"}, "body": MARKER + "\nold survivors"}]


UNTESTED = {"failing_tests": 0, "tests_not_run": 0, "uncovered_lines": 0}


def _result(survivors=(SURVIVOR,), waived=(WAIVED,), bare=(), untested=UNTESTED, capped=0, counts=COUNTS, gate=None, **kw):
    result = {"counts": counts, "survivors": list(survivors), "waived": list(waived), "waivers_without_reason": list(bare),
              "untested": untested, "capped": capped, "gate": gate}
    return {"pr_number": 12, "head_sha": SHA, "status": "ok", "result": result, **kw}


def _post(tmp_path: Path, result, **kw):
    return _run(tmp_path, result, workflow="ci", artifact="mutation-diff-result", **kw)


def test_survivors_are_posted_as_one_sticky_comment_with_a_row_each(tmp_path):
    calls = _post(tmp_path, _result())
    body = next(a for n, a in calls if n == "createComment")
    assert body["issue_number"] == 12 and body["body"].startswith(MARKER + "\n## Mutation of changed lines")
    text = body["body"]
    assert "**⚠️ Tests miss 1 of 6 small breaks of the lines this PR changes**\n" in text
    assert "| ` dokimi/dokimi/x.py `:12 | ` flip-compare ` | ` a == b ` → ` a != b ` | 3 |" in text
    assert "| ` dokimi/dokimi/x.py `:20 | ` bump-int ` | ` 1 ` → ` 2 ` | ` only the sign is read ` |" in text
    assert "4 caught · 1 **missed** · 1 waived\n" in text and "`# mutation-ok[<operator>]: <reason>`" in text
    assert "inconclusive" not in text and "timed out" not in text and "Not checked" not in text  # zeros are not listed
    assert "Warning only" in text and "https://x/run/7" in text
    assert not {"addLabels", "removeLabel"} & set(_names(calls))


def test_with_the_gate_on_the_comment_says_the_job_fails(tmp_path):
    body = _bodies(_post(tmp_path, _result(survivors=[{**SURVIVOR, "gated": True}], gate={"mode": "all"})))[0]
    assert "The job fails while a missed break is not marked harmless." in body and "Warning only" not in body
    assert "| Tests reaching the line | Fails the job |\n|---|---|---|---:|---|\n" in body
    assert "| 3 | yes |" in body


SCOPED = {"mode": "scoped", "paths_file": "scripts/mutation_gate_paths.txt"}


def test_a_scoped_gate_names_its_file_and_marks_gated_and_ungated_rows(tmp_path):
    """#1962 item 3 and the report: a scoped result says which rows fail the job and where the paths are listed."""
    other = {**SURVIVOR, "path": "dokimi/dokimi/eval/y.py", "gated": True}
    body = _bodies(_post(tmp_path, _result(survivors=[SURVIVOR, other], gate=SCOPED)))[0]
    assert ("The job fails while a missed break under the gated paths (` scripts/mutation_gate_paths.txt `) is not "
            "marked harmless; a break elsewhere is a warning.") in body
    assert "Warning only" not in body and "The job fails while a missed break is not" not in body
    assert "| ` dokimi/dokimi/x.py `:12 | ` flip-compare ` | ` a == b ` → ` a != b ` | 3 | no |" in body
    assert "| ` dokimi/dokimi/eval/y.py `:12 | ` flip-compare ` | ` a == b ` → ` a != b ` | 3 | yes |" in body


def test_the_gate_with_both_options_names_its_file_and_says_every_path_fails(tmp_path):
    body = _bodies(_post(tmp_path, _result(gate={**SCOPED, "mode": "all"})))[0]
    assert "The job fails while a missed break is not marked harmless." in body and "under the gated paths" not in body


def test_a_hostile_paths_file_cannot_forge_the_marker_mention_or_break_out_of_its_span(tmp_path):
    hostile = {"mode": "scoped", "paths_file": f"{MARKER} @octocat | ``x`` [l](http://evil)\nnext"}
    body = _bodies(_post(tmp_path, _result(gate=hostile)))[0]
    assert body.count(MARKER) == 1 and "@octocat" not in body
    assert "(``` <!\u200b-- mutation-survivors --> @\u200boctocat \\| ``x`` [l](http://evil) next ```)" in body


def test_a_result_of_the_producer_before_the_gate_is_posted_with_the_gate_unknown(tmp_path):
    """An old-producer run finishing after this poster landed has no survivor ``gated`` and no ``gate``: its rows still update the comment."""
    old = _result(survivors=[{k: v for k, v in SURVIVOR.items() if k != "gated"}])
    del old["result"]["gate"]
    body = _bodies(_post(tmp_path, old, comments=OLD))[0]
    assert "| ` dokimi/dokimi/x.py `:12 | ` flip-compare ` | ` a == b ` → ` a != b ` | 3 |\n" in body
    assert "Fails the job" not in body and "Warning only" not in body and "The job fails" not in body
    assert "_Updated on every push; the full report is in the" in body


def test_a_push_that_kills_every_survivor_marks_the_comment_clean(tmp_path):
    calls = _post(tmp_path, _result(survivors=(), waived=(), counts={**COUNTS, "killed": 6, "survived": 0, "waived": 0}),
                  comments=OLD)
    update = next(a for n, a in calls if n == "updateComment")
    assert update["comment_id"] == 99 and "**✅ Tests catch all 6 small breaks of the lines this PR changes**" in update["body"]
    assert "0 **missed**" in update["body"]
    assert "old survivors" not in update["body"]
    assert "createComment" not in _names(calls)


@pytest.mark.parametrize("counts", [
    {**COUNTS, "killed": 0, "survived": 0, "timeout": 1, "waived": 0},
    {**COUNTS, "killed": 0, "survived": 0, "error": 1, "waived": 0},
    {**COUNTS, "killed": 0, "survived": 0, "waived": 1},
])
def test_a_run_with_nothing_caught_is_not_said_to_catch_all(tmp_path, counts):
    waived = (WAIVED,) if counts["waived"] else ()
    body = _bodies(_post(tmp_path, _result(survivors=(), waived=waived, counts=counts), comments=OLD))[0]
    assert "Tests catch all" not in body and "0 caught" in body
    assert "**⚠️ No break was missed, but only 0 of 1 were caught; the rest were waived, timed out or errored**" in body


@pytest.mark.parametrize(("untested", "said"), [
    ({**UNTESTED, "failing_tests": 3}, "- 3 candidate tests fail with no break, so were left out"),
    ({**UNTESTED, "tests_not_run": 2}, "- 2 candidate test files were not run"),
])
def test_a_run_that_could_not_test_is_not_shown_as_clean(tmp_path, untested, said):
    for comments in (OLD, []):
        calls = _post(tmp_path, _result(survivors=(), untested=untested), comments=comments)
        body = _bodies(calls)[0]
        assert "Tests catch all" not in body and said in body
        assert "**⚠️ Not a clean result: some breaks or tests were left out**" in body
        assert "This is not a clean result:\n" in body and "did not finish" not in body


def test_a_run_that_ran_out_of_time_is_not_shown_as_clean(tmp_path):
    result = _result(survivors=(), waived=())
    result["result"] = {**result["result"], "counts": {**COUNTS, "not run": 1}}
    for comments in (OLD, []):
        body = _bodies(_post(tmp_path, result, comments=comments))[0]
        assert "Tests catch all" not in body and "- 1 break was not tried before the time budget ran out" in body
        assert "1 not tried in time" in body and "This is not a clean result:" in body


def test_a_gap_of_one_is_said_in_the_singular(tmp_path):
    untested = {"failing_tests": 1, "tests_not_run": 1, "uncovered_lines": 1}
    body = _bodies(_post(tmp_path, _result(survivors=(), waived=(), untested=untested, capped=1)))[0]
    assert ("- 1 more break of covered changed lines was over the limit and not tried\n"
            "- 1 candidate test fails with no break, so was left out\n"
            "- 1 candidate test file was not run\n"
            "- 1 changed line was not mutated\n") in body


def test_survivors_of_a_run_that_ran_out_of_time_are_not_the_whole_picture(tmp_path):
    result = _result()
    result["result"] = {**result["result"], "counts": {**COUNTS, "not run": 3}}
    body = _bodies(_post(tmp_path, result))[0]
    assert "**⚠️ Tests miss 1 of 6 small breaks of the lines this PR changes, and the check was not complete**" in body
    assert "Not the whole picture:\n- 3 breaks were not tried before the time budget ran out" in body


def test_survivors_of_a_run_with_failing_tests_do_not_say_a_break_was_left_untried(tmp_path):
    body = _bodies(_post(tmp_path, _result(untested={**UNTESTED, "failing_tests": 2})))[0]
    assert "**⚠️ Tests miss 1 of 6 small breaks of the lines this PR changes, and the check was not complete**" in body
    assert "not every break was tried" not in body


def test_a_run_the_mutant_cap_cut_is_not_shown_as_clean_on_every_changed_line(tmp_path):
    for survivors, counts, headline in (
            ((), {**COUNTS, "killed": 6, "survived": 0, "waived": 0}, "✅ Tests catch all 6 breaks tried; 14 more were over the limit"),
            ((), {**COUNTS, "killed": 5, "survived": 0, "waived": 1},
             "⚠️ No break was missed, but only 5 of 6 were caught; the rest were waived, timed out or errored, "
             "and 14 more were over the limit"),
            ((SURVIVOR,), COUNTS, "⚠️ Tests miss 1 of 6 small breaks of the lines this PR changes, "
                                  "and not every break was tried")):
        body = _bodies(_post(tmp_path, _result(survivors=survivors, waived=(), capped=14, counts=counts), comments=OLD))[0]
        assert f"**{headline}**\n" in body
        assert "- 14 more breaks of covered changed lines were over the limit and not tried" in body


def test_a_first_run_the_cap_cut_with_every_tried_mutant_killed_still_posts_the_cap(tmp_path):
    result = _result(survivors=(), waived=(), capped=14)
    result["result"] = {**result["result"], "counts": {**{k: 0 for k in COUNTS}, "killed": 80}}
    for comments in ([], OLD):
        body = _bodies(_post(tmp_path, result, comments=comments))[0]
        assert "**✅ Tests catch all 80 breaks tried; 14 more were over the limit**" in body
        assert "Not checked:\n- 14 more breaks of covered changed lines were over the limit and not tried" in body


def test_a_run_that_mutated_nothing_because_no_line_was_covered_is_not_shown_as_clean(tmp_path):
    zero = {k: 0 for k in COUNTS}
    untested = {"failing_tests": 0, "tests_not_run": 0, "uncovered_lines": 5}
    result = _result(survivors=(), waived=())
    result["result"] = {**result["result"], "counts": zero, "untested": untested}
    body = _bodies(_post(tmp_path, result, comments=OLD))[0]
    assert "Tests catch all" not in body and "- 5 changed lines were not mutated" in body
    assert "This is not a clean result:" in body


def test_a_run_with_nothing_to_mutate_is_not_said_to_catch_all(tmp_path):
    result = _result(survivors=(), waived=())
    result["result"] = {**result["result"], "counts": {k: 0 for k in COUNTS}}
    body = _bodies(_post(tmp_path, result, comments=OLD))[0]
    assert "Tests catch all" not in body and "✅" not in body
    assert "**No changed line could be mutated, so nothing was checked**\n" in body


def test_a_run_that_left_changed_lines_unmutated_does_not_claim_every_changed_line(tmp_path):
    result = _result(survivors=(), waived=(), untested={**UNTESTED, "uncovered_lines": 5})
    result["result"] = {**result["result"], "counts": {**COUNTS, "killed": 6, "survived": 0, "waived": 0}}
    body = _bodies(_post(tmp_path, result, comments=OLD))[0]
    assert "**✅ Tests catch all 6 breaks tried**\n" in body and "of the lines this PR changes" not in body
    assert "Not checked:\n- 5 changed lines were not mutated" in body


def test_a_malformed_untested_count_posts_nothing(tmp_path):
    for bad in (None, {"failing_tests": -1, "tests_not_run": 0, "uncovered_lines": 0}, {"failing_tests": 0}):
        assert not {"createComment", "updateComment"} & set(_names(_post(tmp_path, _result(untested=bad))))


def test_no_survivor_and_no_earlier_comment_posts_nothing(tmp_path):
    calls = _post(tmp_path, _result(survivors=()))
    assert not {"createComment", "updateComment"} & set(_names(calls))


def test_a_waiver_with_no_reason_is_listed(tmp_path):
    body = _bodies(_post(tmp_path, _result(bare=["dokimi/dokimi/x.py:30"])))[0]
    assert "an unknown operator or no reason waives nothing: ` dokimi/dokimi/x.py:30 `" in body


def test_source_text_cannot_mention_forge_the_marker_break_the_table_or_render(tmp_path):
    hostile = {**SURVIVOR, "original": f"{MARKER} @octocat | ``x`` [l](http://evil)\nnext",
               "path": "dokimi/dokimi/<img src=x>.py"}
    body = _bodies(_post(tmp_path, _result(survivors=[hostile])))[0]
    assert body.count(MARKER) == 1 and "@octocat" not in body
    row = next(ln for ln in body.split("\n") if "octocat" in ln)
    assert row.count(" | ") == 3  # four cells: the source's pipe is escaped, its newline joined
    assert "``` <!\u200b-- mutation-survivors --> @\u200boctocat \\| ``x`` [l](http://evil) next ```" in row


def test_many_long_rows_stay_under_githubs_body_limit(tmp_path):
    row = {**SURVIVOR, "original": "@|" * 40, "replacement": "@|" * 40, "path": "@" * 200}
    # 150 of each keeps result.json under the poster's 200 KiB cap; their rows are twice the body's room
    body = _bodies(_post(tmp_path, _result(survivors=[row] * 150, waived=[{**WAIVED, "reason": "@|" * 40}] * 150,
                                           bare=["@" * 200] * 150)))[0]
    assert len(body) < 65536 and "more in the [ci run](https://x/run/7) summary." in body


def test_both_tables_and_their_notes_stay_within_the_table_cap(tmp_path):
    row = {**SURVIVOR, "original": "a" * 80, "replacement": "b" * 80, "path": "p" * 200}
    body = _bodies(_post(tmp_path, _result(survivors=[row] * 150, waived=[{**WAIVED, "reason": "r" * 80}] * 150)))[0]
    shown = sum(len(ln) + 1 for ln in body.split("\n") if ln.startswith("|") or "more in the" in ln)
    assert shown <= 55000 + 2 and body.count("more in the") == 2
    assert "| Where | Operator | Change | Reason |\n|---|---|---|---|\n|" in body  # the waived table keeps rows


def test_an_error_result_says_the_check_could_not_run_in_the_jobs_own_words(tmp_path):
    body = _bodies(_post(tmp_path, {"pr_number": 12, "head_sha": SHA, "status": "error", "result": None}))[0]
    assert body.startswith(MARKER) and "could not run" in body and "https://x/run/7" in body


@pytest.mark.parametrize(
    "bad",
    [
        _result(status="done"),
        _result(result=None),
        {**_result(), "result": {**_result()["result"], "counts": {**COUNTS, "killed": -1}}},
        {**_result(), "result": {**_result()["result"], "counts": {**COUNTS, "waived": "1"}}},
        _result(survivors=[{**SURVIVOR, "line": 0}]),
        _result(survivors=[{**SURVIVOR, "tests_run": None}]),
        _result(survivors=[{**SURVIVOR, "original": 5}]),
        {**_result(), "result": {**_result()["result"], "survivors": "a, b"}},
        _result(waived=[{**WAIVED, "reason": None}]),
        _result(bare=[3]),
        _result(capped=-1),
        {**_result(), "result": {k: v for k, v in _result()["result"].items() if k != "capped"}},
        _result(pr_number="12"),
        _result(head_sha="b" * 40),
        _result(survivors=[{**SURVIVOR, "gated": "yes"}]),
        _result(gate="all"),
        _result(gate=[]),
        _result(gate={"mode": "some"}),
        _result(gate={}),
        _result(gate={"mode": "scoped"}),
        _result(gate={"mode": "scoped", "paths_file": 5}),
        _result(gate={"mode": "all", "paths_file": 5}),
    ],
)
def test_a_malformed_mutation_result_posts_nothing(tmp_path, bad):
    calls = _post(tmp_path, bad)
    assert not {"createComment", "updateComment", "pulls.get"} & set(_names(calls)) and "warning" in _names(calls)


def test_a_result_for_an_older_head_is_skipped(tmp_path):
    calls = _post(tmp_path, _result(), pr_sha="c" * 40)
    assert not {"createComment", "updateComment"} & set(_names(calls))


def test_a_ci_run_reads_only_its_own_artifact_and_an_unknown_workflow_posts_nothing(tmp_path):
    calls = _run(tmp_path, _result(), workflow="ci", artifact="cli-interface-result")
    assert "download" not in _names(calls) and not _bodies(calls)
    calls = _run(tmp_path, _result(), workflow="docs", artifact="mutation-diff-result")
    assert "download" not in _names(calls) and not _bodies(calls)


def test_a_too_large_mutation_result_replaces_the_stale_comment(tmp_path):
    calls = _post(tmp_path, _result(), size=10**9, comments=OLD)
    update = next(a for n, a in calls if n == "updateComment")
    assert update["body"].startswith(MARKER) and "The mutation result for this commit is too large" in update["body"]


# ---- the producer: ci.yml's mutation-diff job ------------------------------------------------------------------


def _job() -> dict:
    return yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]["mutation-diff"]


def test_the_job_that_runs_pr_code_has_no_write_token():
    wf = yaml.safe_load(CI.read_text(encoding="utf-8"))
    assert wf["permissions"] == {"contents": "read"} and "permissions" not in _job()


def test_the_job_keeps_the_report_of_every_mutant_for_the_window_of_its_reading():
    """research/records/experiment/X069.md reads four weeks of runs by mutant, status and path: the file `--json` writes
    is kept under a name of its own, also when the gate failed the step."""
    steps = _job()["steps"]
    run = next(s for s in steps if s.get("name") == "Mutate changed lines")["run"]
    keep = next(s for s in steps if s.get("with", {}).get("name") == "mutation-diff-report")
    assert "--json mutation-diff.json" in run and keep["with"]["path"] == "dokimi/mutation-diff.json"
    assert keep["with"]["retention-days"] >= 28 and keep["if"] == "${{ !cancelled() }}"
    assert steps.index(keep) > steps.index(next(s for s in steps if s.get("name") == "Mutate changed lines"))


def test_the_poster_does_not_read_the_report_of_every_mutant(tmp_path):
    """The report is PR-controlled data of any size: only the size-capped `mutation-diff-result` is downloaded and posted."""
    calls = _run(tmp_path, _result(), workflow="ci", artifact="mutation-diff-report")
    assert "download" not in _names(calls) and not _bodies(calls)


def _step_args(value: str | None, tmp_path: Path) -> tuple[list[str], str]:
    """Run the step's shell with ``python`` an echo of its arguments: (the arguments, what the step printed)."""
    step = next(s for s in _job()["steps"] if s.get("name") == "Mutate changed lines")
    assert step["env"]["MUTATION_GATE"] == "${{ vars.MUTATION_GATE }}"
    env = {"PATH": os.environ["PATH"], "BASE_REF": "main", **({} if value is None else {"MUTATION_GATE": value})}
    script = "python() { printf 'ARG %s\\n' \"$@\"; }\n" + step["run"]
    done = subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", check=True)
    return [ln[4:] for ln in done.stdout.splitlines() if ln.startswith("ARG ")], done.stdout


@pytest.mark.parametrize(("value", "gate"), [
    (None, []), ("", []),
    ("scoped", ["--gate-paths", "scripts/mutation_gate_paths.txt"]),
    ("true", ["--fail-on-survivor"]),
])
def test_the_gate_is_off_unless_the_repository_variable_is_true(tmp_path, value, gate):
    """#1962 item 3: scoped passes the paths file, true gates every path, unset or empty adds nothing and warns of nothing.

    It keeps the name of the test of the old step text, which this one replaces by running the step's shell.
    """
    args, out = _step_args(value, tmp_path)
    assert args[0] == "scripts/mutate_changed.py"
    assert args[1:3] == ["--base", "origin/main"]
    assert args[3:] == ["--max-mutants", "80", "--budget", "900", "--mutant-timeout", "120", "--json", "mutation-diff.json",
                        "--markdown", "mutation-diff.md", "--comment-json", "mutation-diff-comment.json", *gate]
    assert "::warning" not in out


@pytest.mark.parametrize("value", ["Scoped", "scoped ", "1", "false", 'x"; echo pwned; "'])
def test_a_misspelt_value_adds_no_gate_and_says_so_with_the_value_it_read(tmp_path, value):
    args, out = _step_args(value, tmp_path)
    assert args[-2:] == ["--comment-json", "mutation-diff-comment.json"]
    assert f'::warning::MUTATION_GATE is "{value}", not scoped or true: the job warns only\n' in out
    assert "pwned" not in out.replace(value, "")


def test_the_result_is_uploaded_even_when_the_gate_fails_the_mutation_step():
    steps = _job()["steps"]
    pack = next(i for i, s in enumerate(steps) if s.get("name") == "Package the result for the PR comment")
    upload = steps[pack + 1]
    assert steps[pack]["if"] == upload["if"] == "${{ !cancelled() }}"
    assert upload["uses"].startswith("actions/upload-artifact@") and upload["with"]["name"] == "mutation-diff-result"
    assert '"status": "ok" if p.is_file() else "error"' in steps[pack]["run"]
