# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`dokimi report summary`: one summary over cli_output.v1 documents (#749)."""

from __future__ import annotations

import errno
import json
import subprocess
import sys
from pathlib import Path

import pytest

from dokimi import cli_output
from dokimi.report.summary import render, summarize

CLI = Path(__file__).resolve().parents[1] / "cli.py"


def _doc(tmp: Path, name: str, kind: str, **fields) -> Path:
    p = tmp / name
    p.write_text(json.dumps(cli_output.envelope(kind, **fields)), encoding="utf-8")
    return p


def test_rows_keep_each_documents_own_verdict(tmp_path):
    _doc(tmp_path, "a.json", "repo scan", verdict="pass", subjects=[{"subject": "s1", "verdict": "pass"}])
    _doc(tmp_path, "b.json", "memory lint", subjects=[{"subject": "s1", "verdict": "fail"},
                                                      {"subject": "s2", "verdict": None}])
    out = summarize([str(tmp_path)])
    states = {c["kind"]: c["state"] for c in out["checks"]}
    assert states == {"repo scan": "pass", "memory lint": "report_only"}
    assert out["overall"] == "pass"  # a null verdict is report-only, never promoted to a fail
    assert out["subjects"] == [
        {"subject": "s1", "verdicts": {"repo scan": "pass", "memory lint": "fail"}, "findings": []},
        {"subject": "s2", "verdicts": {"memory lint": None}, "findings": []}]


def test_missing_unreadable_and_foreign_inputs_stay_rows(tmp_path):
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "other.json").write_text(json.dumps({"schema_version": "plan.v1"}), encoding="utf-8")
    good = _doc(tmp_path, "ok.json", "repo scan", verdict="pass")
    out = summarize([str(tmp_path / "bad.json"), str(tmp_path / "other.json"), str(good),
                     str(tmp_path / "absent.json")])
    assert [c["state"] for c in out["checks"]] == ["invalid", "invalid", "pass", "not_run"]
    assert out["overall"] == "invalid"
    assert summarize([str(tmp_path / "absent.json")])["overall"] == "not_run"


def test_failed_status_and_cost_are_shown(tmp_path):
    p = tmp_path / "x.json"
    p.write_text(json.dumps(cli_output.error_document("arms run", "infra", "docker gone",
                                                      cost={"spent_usd": 1.5, "cap_usd": 5.0})), encoding="utf-8")
    out = summarize([str(p)])
    assert out["overall"] == "failed" and out["spent_usd"] == 1.5
    assert out["checks"][0]["reason"] == "docker gone"
    md = render(out, "markdown")
    assert "| arms run |" in md and "1.5 / 5.0" in md and "docker gone" in md


def test_annotations_escape_messages(tmp_path):
    p = _doc(tmp_path, "x.json", "catalog check", verdict="fail", reason="two\nlines 100%",
             subjects=[{"subject": "a::b", "verdict": "fail"}])
    lines = render(summarize([str(p)]), "annotations").splitlines()
    assert lines == ["::warning title=catalog check::fail: two%0Alines 100%25",
                     "::warning title=catalog check::a::b: fail"]


def test_markdown_escapes_pipes_and_marks_absent_subjects(tmp_path):
    _doc(tmp_path, "a.json", "k1", verdict="pass", reason="a|b", subjects=[{"subject": "s", "verdict": "pass"}])
    _doc(tmp_path, "b.json", "k2", verdict="pass")
    md = render(summarize([str(tmp_path)]), "markdown")
    assert "a\\|b" in md and "| s | pass | not in run |" not in md  # k2 has no subject column
    assert "| s | pass |" in md


def test_markdown_summary_column_escapes_a_pipe_once(tmp_path):
    _doc(tmp_path, "a.json", "k1", verdict="pass", summary={"value": "a|b", "none": None, "html": "<b>"})
    md = render(summarize([str(tmp_path)]), "markdown")
    assert "| value a\\|b, none —, html &lt;b&gt; |" in md
    _doc(tmp_path, "b.json", "k2", verdict="pass")
    row = next(line for line in render(summarize([str(tmp_path)]), "markdown").splitlines() if line.startswith("| k2 |"))
    assert row.endswith("| — | — |")  # no summary facts: a dash, not an empty cell


def test_markdown_source_column_keeps_a_backslash_before_a_pipe_single(tmp_path):
    _doc(tmp_path, "a\\|b.json", "k1", verdict="pass")
    md = render(summarize([str(tmp_path)]), "markdown")
    assert "a\\\\|b.json` |" in md and "a\\\\\\|b" not in md  # the table step leaves `a\|b.json` in the code span


def _summary_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(CLI), "report", "summary", *args], capture_output=True, text=True)


def test_cli_refuses_a_named_input_that_is_missing_and_writes_nothing(tmp_path):
    # B1 (review of #94): a gate reading the summary must not pass on a typo'd path (exit 2, input refusal).
    out = tmp_path / "r" / "summary.json"
    done = _summary_cli(str(tmp_path / "nope.json"), "--format", "json", "--out", str(out))
    assert done.returncode == 2 and "no such file or directory" in done.stderr and done.stdout == ""
    assert not out.exists()


def test_cli_refuses_an_empty_path_even_when_the_cwd_has_a_document(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _doc(tmp_path, "scan.json", "repo scan", verdict="pass")
    done = _summary_cli("", "--out", "summary.md")
    assert done.returncode == 2 and "input path is empty" in done.stderr and done.stdout == ""
    assert not (tmp_path / "summary.md").exists()


def test_cli_refuses_a_path_the_filesystem_cannot_check(tmp_path, monkeypatch):
    name = tmp_path / "too-long.json"
    out = tmp_path / "summary.md"
    original_stat = Path.stat

    def stat(path, **kwargs):
        if path == name:
            raise OSError(errno.ENAMETOOLONG, "File name too long", str(path))
        return original_stat(path, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    code, stdout, stderr = _main("report", "summary", str(name), "--out", str(out))
    assert code == 2 and stdout == ""
    assert "File name too long" in stderr and str(name) in stderr and "Traceback" not in stderr
    assert not out.exists()


def test_cli_refuses_a_missing_path_next_to_a_good_document(tmp_path):
    good = _doc(tmp_path, "ok.json", "repo scan", verdict="pass")
    done = _summary_cli(str(good), str(tmp_path / "gone.json"))
    assert done.returncode == 2 and str(tmp_path / "gone.json") in done.stderr and done.stdout == ""


@pytest.mark.parametrize("directories", [("empty",), ("empty-a", "empty-b")])
def test_cli_refuses_inputs_that_hold_no_document(tmp_path, directories):
    inputs = [tmp_path / name for name in directories]
    for directory in inputs:
        directory.mkdir()
    out = tmp_path / "summary.md"
    done = _summary_cli(*(str(directory) for directory in inputs), "--out", str(out))
    assert done.returncode == 2 and "no *.json file to summarize" in done.stderr and done.stdout == ""
    assert not out.exists()


def test_cli_reads_a_document_from_a_directory(tmp_path):
    source = _doc(tmp_path, "scan.json", "repo scan", verdict="pass")
    done = _summary_cli(str(tmp_path), "--format", "json")
    assert done.returncode == 0, done.stderr
    assert [(c["source"], c["kind"], c["state"]) for c in json.loads(done.stdout)["checks"]] == [
        (str(source), "repo scan", "pass"),
    ]


def test_cli_reads_a_named_file_whatever_its_name(tmp_path):
    f = tmp_path / "result.txt"
    f.write_text("{", encoding="utf-8")
    done = _summary_cli(str(f), "--format", "json")
    assert done.returncode == 0, done.stderr
    assert [c["state"] for c in json.loads(done.stdout)["checks"]] == ["invalid"]


def test_cli_keeps_an_empty_directory_beside_a_document_as_a_not_run_row(tmp_path):
    good = _doc(tmp_path, "ok.json", "repo scan", verdict="pass")
    empty = tmp_path / "empty"
    empty.mkdir()
    done = _summary_cli(str(empty), str(good), "--format", "json")
    assert done.returncode == 0, done.stderr
    assert [c["state"] for c in json.loads(done.stdout)["checks"]] == ["not_run", "pass"]


# --- the leaves that opt in (#749 layer 2) and their findings in the summary ---

import contextlib  # noqa: E402
import io  # noqa: E402
from unittest.mock import patch  # noqa: E402

from dokimi.artifacts import schema_errors  # noqa: E402
from dokimi.cli import main  # noqa: E402


def _main(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), patch.object(sys, "argv", ["dokimi", *argv]):
        try:
            main()
        except SystemExit as exc:
            code = int(exc.code) if isinstance(exc.code, int) else (1 if exc.code else 0)
    return code, out.getvalue(), err.getvalue()


def _catalog(tmp: Path, broken: bool = False) -> Path:
    root = tmp / "catalog"
    for name in ("alpha", "beta"):
        skill = root / "skills" / name
        skill.mkdir(parents=True)
        text = f"---\nname: {name}\ndescription: Use for {name} tasks.\n---\nRun the checks.\n"
        if broken and name == "beta":
            text = "---\nname: [unclosed\n---\n"
        (skill / "SKILL.md").write_text(text, encoding="utf-8")
    return root


def test_catalog_check_json_is_one_document_with_a_subject_per_skill(tmp_path):
    code, out, _ = _main("catalog", "check", "--root", str(_catalog(tmp_path, broken=True)), "--kind", "skills", "--json")
    doc = json.loads(out)
    assert code == 1 and schema_errors("cli_output.v1", doc) == []
    assert (doc["kind"], doc["verdict"]) == ("catalog check", "fail")
    subjects = {s["subject"]: s for s in doc["subjects"]}
    assert subjects["alpha"]["verdict"] == "pass"
    assert subjects["beta"]["verdict"] == "fail" and subjects["beta"]["findings"][0]["level"] == "error"
    assert subjects["beta"]["findings"][0]["file"].endswith("SKILL.md")


def test_catalog_check_json_refuses_format_json(tmp_path):
    code, out, _ = _main("catalog", "check", "--root", str(_catalog(tmp_path)), "--json", "--format", "json")
    assert code == 2 and json.loads(out)["error"]["code"] == "input"


def test_catalog_eval_json_names_each_skill_and_keeps_its_receipts(tmp_path):
    root = _catalog(tmp_path)
    out_dir = tmp_path / "out"
    code, out, _ = _main("catalog", "eval", str(root), "--tier", "static", "--out-dir", str(out_dir), "--json")
    doc = json.loads(out)
    assert schema_errors("cli_output.v1", doc) == []
    assert doc["kind"] == "catalog eval" and doc["verdict"] in ("pass", "fail")
    assert code == (0 if doc["verdict"] == "pass" else 1)
    assert {s["subject"] for s in doc["subjects"]} == {"alpha", "beta"}
    assert (out_dir / "report.md").is_file()


def test_skill_routing_json_is_report_only_and_its_summary_goes_to_stderr(tmp_path):
    def skill(name, description):
        d = tmp_path / name
        d.mkdir()
        (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n\n# B\n\n## A section here\n",
                                    encoding="utf-8")
        return str(d)
    code, out, err = _main("skill", "routing", skill("a", "profile a binary"), "--competitors",
                           skill("b", "tune a database"), "--queries-from-headings",
                           "--out", str(tmp_path / "r.json"), "--json")
    doc = json.loads(out)
    assert code == 0 and schema_errors("cli_output.v1", doc) == []
    assert doc["verdict"] is None and doc["subjects"] == [{"subject": "a", "verdict": None}]
    assert doc["summary"]["queries_self_derived"] is True and "triage only" in err
    assert doc["cost"]["spent_usd"] == 0.0


def test_findings_become_located_annotations_and_counts(tmp_path):
    doc = cli_output.envelope("catalog check", verdict="fail", subjects=[{"subject": "s", "verdict": "fail", "findings": [
        cli_output.finding("error", "load-error", "bad yaml", "skills/s/SKILL.md"),
        cli_output.finding("warn", "w", "x", "a,b:c.md", 3)]}])
    assert schema_errors("cli_output.v1", doc) == []
    p = tmp_path / "c.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    summary = summarize([str(p)])
    lines = render(summary, "annotations").splitlines()
    assert "::error file=skills/s/SKILL.md,title=catalog check load-error::s: bad yaml" in lines
    assert "::warning file=a%2Cb%3Ac.md,line=3,title=catalog check w::s: x" in lines
    assert not any(line.endswith("s: fail") for line in lines)  # the findings stand in for the bare verdict
    assert "| s | fail (2 findings) |" in render(summary, "markdown")


def test_summary_values_are_a_column(tmp_path):
    _doc(tmp_path, "a.json", "repo scan", summary={"claims": {"ok": 3, "fail": 1}, "files": 2, "big": [1]})
    md = render(summarize([str(tmp_path)]), "markdown")
    assert "claims.ok 3, claims.fail 1, files 2" in md and "dokimi_version" not in md and "big" not in md


def test_the_report_action_runs_the_renderer_and_parses_nothing():
    import yaml

    action = yaml.safe_load((CLI.parent.parent / "actions" / "report" / "action.yml").read_text(encoding="utf-8"))
    runs = "\n".join(s.get("run", "") for s in action["runs"]["steps"])
    assert "python" not in runs and "jq" not in runs.replace("--jq", "")
    for fmt in ("markdown", "json", "annotations"):
        assert f"dokimi report summary --format {fmt}" in runs
    assert '-- "$OUT"' in runs and "GITHUB_STEP_SUMMARY" in runs
    assert set(action["inputs"]) == {"out-dir", "comment", "github-token", "artifact-name"}


def test_repo_eval_renders_validate_and_scan_with_the_renderer():
    wf = (CLI.parent.parent / ".github" / "workflows" / "repo-eval.yml").read_text(encoding="utf-8")
    assert 'dokimi report summary validate.json >> "$GITHUB_STEP_SUMMARY"' in wf
    assert 'dokimi report summary repo-scan.json >> "$GITHUB_STEP_SUMMARY"' in wf
    assert 'report summary "$RUNNER_TEMP/' not in wf  # the Source column is the file name, not the runner path
    assert '["counts"]' not in wf  # no leaf field read in YAML for these two


def _data_doc(tmp: Path, name: str = "repo-scan.json", **data) -> Path:
    return _doc(tmp, name, "repo scan", data=data)


def test_a_repo_scan_document_gets_a_claim_counts_notice_before_its_other_lines(tmp_path):
    p = _doc(tmp_path, "repo-scan.json", "repo scan", verdict="fail", reason="failed: 1 claim(s) failed",
             data={"counts": {"ok": 446, "unresolved": 12, "ignored": 12, "fail": 0, "total": 458}},
             subjects=[{"subject": "AGENTS.md", "verdict": "fail", "findings": [
                 cli_output.finding("warn", "fail_missing", "gone", "AGENTS.md", 4)]}])
    lines = render(summarize([str(p)]), "annotations").splitlines()
    assert lines[0] == "::notice title=repo scan::claims: 458 (ok 446, unresolved 12 (12 ignored), fail 0)"
    assert lines[1].startswith("::warning title=repo scan::fail:")
    assert len(lines) == 3


def test_the_counts_notice_leaves_out_a_zero_ignored_count_and_adds_the_baseline(tmp_path):
    p = _data_doc(tmp_path, counts={"ok": 1, "unresolved": 0, "ignored": 0, "fail": 2, "total": 3},
                  baseline={"source": "b.json", "known": 1, "new": 1, "fixed": 0})
    assert render(summarize([str(p)]), "annotations") == (
        "::notice title=repo scan::claims: 3 (ok 1, unresolved 0, fail 2); baseline: 1 new fail, 1 known, 0 fixed\n")


@pytest.mark.parametrize("data", [
    None, [], {}, {"counts": None}, {"counts": {"ok": 1}},
    {"counts": {"unresolved": 0, "fail": 0, "total": 1}}, {"counts": {"ok": 1, "fail": 0, "total": 1}},
    {"counts": {"ok": 1, "unresolved": 0, "total": 1}}, {"counts": {"ok": 1, "unresolved": 0, "fail": 0}},
    {"counts": {"ok": True, "unresolved": 0, "fail": 0, "total": 1}},
    {"counts": {"ok": "1", "unresolved": 0, "fail": 0, "total": 1}}])
def test_a_repo_scan_document_without_usable_counts_gets_no_notice(tmp_path, data):
    p = _doc(tmp_path, "repo-scan.json", "repo scan", data=data)
    assert render(summarize([str(p)]), "annotations") == ""


@pytest.mark.parametrize("baseline", [
    {"new": 1}, {"known": 1, "fixed": 0}, {"new": 1, "fixed": 0}, {"new": 1, "known": 1}, {"new": "1", "known": 1, "fixed": 0}])
def test_a_malformed_baseline_block_is_left_out_of_the_notice(tmp_path, baseline):
    p = _data_doc(tmp_path, counts={"ok": 1, "unresolved": 0, "fail": 0, "total": 1}, baseline=baseline)
    assert render(summarize([str(p)]), "annotations") == "::notice title=repo scan::claims: 1 (ok 1, unresolved 0, fail 0)\n"


def test_the_markdown_summary_shows_the_baseline_line_of_a_baselined_scan_only(tmp_path):
    counts = {"ok": 1, "unresolved": 0, "fail": 2, "total": 3}
    with_baseline = _data_doc(tmp_path, "with.json", counts=counts, baseline={"known": 1, "new": 1, "fixed": 0})
    without = _data_doc(tmp_path, "without.json", counts=counts)
    assert f"\nbaseline of `{with_baseline}`: 1 new fail, 1 known, 0 fixed\n" in render(summarize([str(with_baseline)]), "markdown")
    assert "baseline" not in render(summarize([str(without)]), "markdown")


def test_merged_markdown_names_the_scan_each_baseline_line_belongs_to(tmp_path):
    counts = {"ok": 1, "unresolved": 0, "fail": 2, "total": 3}
    a = _data_doc(tmp_path, "a.json", counts=counts, baseline={"known": 1, "new": 1, "fixed": 0})
    plain = _data_doc(tmp_path, "plain.json", counts=counts)
    b = _data_doc(tmp_path, "b.json", counts=counts, baseline={"known": 0, "new": 2, "fixed": 3})
    md = render(summarize([str(a), str(plain), str(b)]), "markdown")
    assert f"\nbaseline of `{a}`: 1 new fail, 1 known, 0 fixed\n" in md
    assert f"\nbaseline of `{b}`: 2 new fail, 0 known, 3 fixed\n" in md
    assert md.count("baseline of") == 2


def test_another_kind_with_counts_in_its_data_gets_no_notice(tmp_path):
    p = _doc(tmp_path, "x.json", "memory lint", data={"counts": {"ok": 1, "unresolved": 0, "fail": 0, "total": 1}})
    assert render(summarize([str(p)]), "annotations") == ""


def test_repo_scan_subjects_put_each_failing_claim_at_its_file_and_line():
    from dokimi.commands.repo_scan import scan_subjects

    subjects = scan_subjects({"files": ["AGENTS.md", "CLAUDE.md"], "claims": [
        {"file": "AGENTS.md", "line": 4, "status": "fail_missing", "kind": "path", "claim": "src/x.py", "why": "absent"},
        {"file": "AGENTS.md", "line": 5, "status": "ok", "kind": "path", "claim": "src", "why": None}]})
    assert [s["subject"] for s in subjects] == ["AGENTS.md", "CLAUDE.md"]
    (f,) = subjects[0]["findings"]
    assert (f["file"], f["line"], f["code"]) == ("AGENTS.md", 4, "fail_missing") and subjects[1]["findings"] == []
    assert f["level"] == "warn"


def _claim(status: str, line: int = 4, **extra) -> dict:
    return {"file": "AGENTS.md", "line": line, "status": status, "kind": "path", "claim": "dist/x", "why": "tried dist/x",
            **extra}


def test_a_boolean_line_is_no_line_number():
    from dokimi.commands.repo_scan import scan_subjects

    (subject,) = scan_subjects({"files": ["AGENTS.md"], "claims": [_claim("fail_missing", True)]})
    assert [f["line"] for f in subject["findings"]] == [None]


def test_a_claim_on_line_one_keeps_its_line_and_line_zero_is_none():
    from dokimi.commands.repo_scan import scan_subjects

    (subject,) = scan_subjects({"files": ["AGENTS.md"], "claims": [_claim("unresolved", 1), _claim("unresolved", 0)]})
    assert [f["line"] for f in subject["findings"]] == [1, None]


def test_an_unresolved_claim_is_an_info_finding_with_the_message_and_code_of_a_failing_claim():
    from dokimi.commands.repo_scan import scan_subjects

    long = "p/" * 60
    claims = [_claim("unresolved"), _claim("unresolved_identifier", 5, kind="identifier", claim=long, why="not in tree"),
              _claim("unresolved_ignored", 6), _claim("ok", 7), _claim("ok_stem", 8),
              _claim("fail_missing", 9), _claim("fail_missing", 10, baselined=True)]
    (subject,) = scan_subjects({"files": ["AGENTS.md"], "claims": claims})
    got = [(f["level"], f["code"], f["line"], f["message"]) for f in subject["findings"]]
    assert subject["verdict"] is None
    assert got == [
        ("info", "unresolved", 4, "path: `dist/x`: tried dist/x"),
        ("info", "unresolved_identifier", 5, f"identifier: `{long[:80]}`: not in tree"),
        ("warn", "fail_missing", 9, "path: `dist/x`: tried dist/x"),
        ("info", "fail_missing", 10, "path: `dist/x`: tried dist/x (known: in the baseline)")]


def _scan_doc(tmp_path, claims):
    from dokimi.commands.repo_scan import scan_subjects

    payload = {"files": ["AGENTS.md"], "claims": claims}
    doc = cli_output.envelope("repo scan", subjects=scan_subjects(payload))
    assert schema_errors("cli_output.v1", doc) == []
    p = tmp_path / "scan.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    return summarize([str(p)])


def test_unresolved_findings_render_as_notice_and_note_and_change_no_verdict(tmp_path):
    summary = _scan_doc(tmp_path, [_claim("unresolved")])
    bare = _scan_doc(tmp_path, [])
    assert "::notice file=AGENTS.md,line=4,title=repo scan unresolved::AGENTS.md: path: `dist/x`: tried dist/x" in \
        render(summary, "annotations").splitlines()
    (result,) = json.loads(render(summary, "sarif"))["runs"][0]["results"]
    assert result["level"] == "note" and result["ruleId"].endswith("/unresolved")
    assert "| AGENTS.md | repo scan | info | AGENTS.md:4 | unresolved |" in render(summary, "markdown")
    assert (summary["overall"], [c["state"] for c in summary["checks"]]) == (bare["overall"], [c["state"] for c in bare["checks"]])
    assert [s["verdicts"] for s in summary["subjects"]] == [s["verdicts"] for s in bare["subjects"]]


def test_a_long_list_of_unresolved_claims_is_capped_by_the_summary(tmp_path):
    from dokimi.report.summary import MAX_LISTED

    n = MAX_LISTED + 3
    summary = _scan_doc(tmp_path, [_claim("unresolved", i + 1) for i in range(n)])
    md = render(summary, "markdown")
    assert md.count("| unresolved |") == MAX_LISTED and "3 more findings" in md
    assert render(summary, "annotations").count("::notice") == n


def test_the_capped_findings_table_lists_errors_and_warnings_before_info(tmp_path):
    from dokimi.commands.repo_scan import scan_subjects
    from dokimi.report.summary import MAX_LISTED

    claims = [_claim("unresolved_identifier", i + 1) for i in range(MAX_LISTED)]
    payload = {"files": ["AGENTS.md", "CLAUDE.md"], "claims": claims + [
        {"file": "CLAUDE.md", "line": 2, "status": "fail_missing", "kind": "path", "claim": "src/x.py", "why": "absent"}]}
    p = tmp_path / "scan.json"
    p.write_text(json.dumps(cli_output.envelope("repo scan", subjects=scan_subjects(payload))), encoding="utf-8")
    md = render(summarize([str(p)]), "markdown")
    assert "| CLAUDE.md | repo scan | warn | CLAUDE.md:2 | fail_missing |" in md
    assert md.count("| unresolved_identifier |") == MAX_LISTED - 1 and "1 more findings" in md


def test_the_capped_findings_table_lists_an_error_before_warnings(tmp_path):
    from dokimi.report.summary import MAX_LISTED

    warns = [cli_output.finding("warn", "w", "x", "a.md", i + 1) for i in range(MAX_LISTED)]
    doc = cli_output.envelope("catalog check", verdict="fail", subjects=[
        {"subject": "a", "verdict": "fail", "findings": warns},
        {"subject": "b", "verdict": "fail", "findings": [cli_output.finding("error", "load-error", "bad yaml", "b.md")]}])
    p = tmp_path / "c.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    md = render(summarize([str(p)]), "markdown")
    assert "| b | catalog check | error | b.md | load-error | bad yaml |" in md
    assert md.count("| warn |") == MAX_LISTED - 1 and "1 more findings" in md


# --- review round: what a bad input or a second document of one kind must not hide ---


def test_an_empty_directory_stays_a_not_run_row(tmp_path):
    good = _doc(tmp_path, "ok.json", "repo scan", verdict="pass")
    empty = tmp_path / "empty-results"
    empty.mkdir()
    out = summarize([str(empty), str(good)])
    assert [c["state"] for c in out["checks"]] == ["not_run", "pass"]
    assert out["checks"][0]["source"] == str(empty) and out["overall"] == "not_run"


def test_malformed_envelope_fields_are_invalid_rows_not_a_crash(tmp_path):
    _doc(tmp_path, "a.json", "ok", verdict="pass")
    docs = {"verdict": {"verdict": ["pass"]}, "status": {"status": "broken", "verdict": "pass"},
            "cost": {"cost": {"spent_usd": "1", "cap_usd": None}},
            "subjects": {"subjects": [{"subject": "s", "verdict": "maybe"}]}}
    for field, fields in docs.items():
        p = tmp_path / f"{field}.json"
        doc = cli_output.envelope("repo scan")
        doc.update(fields)
        p.write_text(json.dumps(doc), encoding="utf-8")
    out = summarize([str(tmp_path)])
    rows = {Path(c["source"]).stem: c for c in out["checks"]}
    assert rows["a"]["state"] == "pass" and out["overall"] == "invalid"
    for field in docs:
        assert (rows[field]["state"], rows[field]["reason"]) == ("invalid", f"{field} malformed")


def test_a_non_boolean_priced_is_an_invalid_row(tmp_path):
    _doc(tmp_path, "a.json", "repo hits", verdict="pass", cost={"spent_usd": 0.0, "priced": "false"})
    _doc(tmp_path, "b.json", "repo scan", verdict="pass", cost={"spent_usd": 0.0, "priced": None})
    out = summarize([str(tmp_path)])
    assert [(c["state"], c["reason"]) for c in out["checks"]] == [("invalid", "cost malformed"), ("pass", None)]


def test_two_documents_of_one_kind_keep_each_subject_verdict(tmp_path):
    _doc(tmp_path, "a.json", "memory lint", subjects=[{"subject": "s1", "verdict": "fail"}])
    _doc(tmp_path, "b.json", "memory lint", subjects=[{"subject": "s1", "verdict": "pass"}])
    out = summarize([str(tmp_path)])
    assert out["subjects"][0]["verdicts"] == {"memory lint": "fail",
                                              f"memory lint ({tmp_path / 'b.json'})": "pass"}
    assert "::warning title=memory lint::s1: fail" in render(out, "annotations")
    assert f"memory lint ({tmp_path / 'b.json'})" in render(out, "markdown")


def test_same_kind_documents_with_different_subjects_keep_one_key_each(tmp_path):
    _doc(tmp_path, "a.json", "memory lint", subjects=[{"subject": "s1", "verdict": "fail"}])
    _doc(tmp_path, "b.json", "memory lint", subjects=[{"subject": "s1", "verdict": "pass"},
                                                       {"subject": "s2", "verdict": "pass"}])
    out = summarize([str(tmp_path), str(tmp_path / "b.json")])
    b = f"memory lint ({tmp_path / 'b.json'})"
    by = {s["subject"]: s["verdicts"] for s in out["subjects"]}
    assert by["s1"] == {"memory lint": "fail", b: "pass", f"{b} #3": "pass"}
    assert by["s2"] == {b: "pass", f"{b} #3": "pass"}
    assert "not in run" in render(out, "markdown")  # s2 is absent from a.json only


def test_reason_and_findings_of_the_wrong_type_are_invalid_rows(tmp_path):
    bad = {"reason": {"reason": 123}, "error": {"error": {"message": 5}},
           "empty-finding": {"subjects": [{"subject": "s", "verdict": "pass", "findings": [{}]}]}}
    for name, fields in bad.items():
        doc = cli_output.envelope("repo scan")
        doc.update(fields)
        (tmp_path / f"{name}.json").write_text(json.dumps(doc), encoding="utf-8")
    out = summarize([str(tmp_path)])
    assert {Path(c["source"]).stem: c["state"] for c in out["checks"]} == {k: "invalid" for k in bad}
    assert not out["subjects"]


def test_markdown_subject_header_escapes_the_kind(tmp_path):
    _doc(tmp_path, "a.json", "scan|lint", subjects=[{"subject": "s", "verdict": "pass"}])
    md = render(summarize([str(tmp_path)]), "markdown")
    assert "| Subject | scan\\|lint |" in md and "| s | pass |" in md


def test_subject_annotation_title_escapes_its_delimiters(tmp_path):
    p = _doc(tmp_path, "a.json", "scan,file=other.py,line=1", subjects=[{"subject": "s", "verdict": "fail"}])
    assert render(summarize([str(p)]), "annotations").splitlines()[-1] == \
        "::warning title=scan%2Cfile=other.py%2Cline=1::s: fail"


def test_the_json_summary_conforms_to_its_schema(tmp_path):
    from dokimi.artifacts import SCHEMA_VERSIONS

    _doc(tmp_path, "a.json", "catalog check", verdict="fail", cost={"spent_usd": 0.5, "cap_usd": 1.0},
         subjects=[{"subject": "s", "verdict": "fail", "findings": [
             cli_output.finding("error", "x", "m", "SKILL.md", 3)]}])
    (tmp_path / "bad.json").write_text("{", encoding="utf-8")
    doc = json.loads(render(summarize([str(tmp_path), str(tmp_path / "gone.json")]), "json"))
    assert SCHEMA_VERSIONS["report_summary"] == doc["schema_version"] == "report_summary.v1"
    assert schema_errors("report_summary.v1", doc) == []
    assert schema_errors("report_summary.v1", {**doc, "overall": "great"}) != []


def test_catalog_check_json_refuses_jsonl(tmp_path):
    code, out, _ = _main("catalog", "check", "--root", str(_catalog(tmp_path)), "--per-skill", "--jsonl",
                         str(tmp_path / "rows.jsonl"), "--json")
    assert code == 2 and "--jsonl" in json.loads(out)["error"]["message"]


def _routed_skill(tmp_path, dirname="a-dir", name="a"):
    d = tmp_path / dirname
    d.mkdir()
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: profile a binary\n---\n\n# B\n\n## A section here\n",
                                encoding="utf-8")
    c = tmp_path / "b"
    c.mkdir()
    (c / "SKILL.md").write_text("---\nname: b\ndescription: tune a database\n---\n\n# B\n", encoding="utf-8")
    return d, c


_ARM = {"selection_rate": 0.5, "selection_rate_among_answered": 0.5, "n_queries": 1, "n_calls": 2, "n_abstained": 0,
        "n_failed": 0, "repeats": 1, "model": "m", "noise": None}


def _routing_with_model(tmp_path, d, c, model_arm, artifact=None, *, unpriced=False):
    from dokimi.metrics.usage import UsageRecord
    from dokimi.novelty.client import LLMClient

    usage = [UsageRecord(cost_usd=0.25), UsageRecord(cost_usd=None if unpriced else 0.0)]
    client = LLMClient(model="m", provider="openai", role="selector", usage=usage, calls=len(usage))
    with patch("dokimi.novelty.cost.client", return_value=client), \
            patch("dokimi.novelty.routing.model_routing", return_value=model_arm):
        return _main("skill", "routing", artifact or str(d), "--competitors", str(c), "--queries-from-headings",
                     "--model", "m", "--max-usd", "1", "--out", str(tmp_path / "r.json"), "--json")


def test_skill_routing_json_names_the_loaded_skill_and_carries_the_model_rate(tmp_path, monkeypatch):
    d, c = _routed_skill(tmp_path)
    monkeypatch.chdir(d)
    code, out, _ = _routing_with_model(tmp_path, d, c, _ARM, artifact=".")
    doc = json.loads(out)
    assert code == 0 and schema_errors("cli_output.v1", doc) == []
    assert doc["subjects"] == [{"subject": "a", "verdict": None}]
    assert doc["summary"]["model_selection_rate"] == 0.5


def test_skill_routing_json_of_a_capped_run_keeps_its_document_and_its_exit(tmp_path):
    from dokimi.novelty.noise import partial_record

    d, c = _routed_skill(tmp_path)
    arm = {**_ARM, "partial": partial_record("spend cap reached", 1, 2, "spend_cap")}
    code, out, _ = _routing_with_model(tmp_path, d, c, arm)
    doc = json.loads(out)
    assert code == 3 and schema_errors("cli_output.v1", doc) == []  # a budget stop that kept its result (docs/quickstart.md)
    assert (doc["status"], doc["reason"]) == ("budget_stopped", "spend cap reached")
    assert doc["cost"]["spent_usd"] == 0.25 and doc["artifacts"]["out"] == str(tmp_path / "r.json")


def test_the_report_action_uploads_after_a_failed_comment_and_finds_its_own_comment():
    import yaml

    steps = yaml.safe_load((CLI.parent.parent / "actions" / "report" / "action.yml").read_text(encoding="utf-8"))["runs"]["steps"]
    by_name = {s["name"]: s for s in steps}
    assert "always()" in by_name["Upload out-dir"]["if"]
    sticky_step = by_name["Sticky pull request comment"]
    assert "!cancelled()" in sticky_step["if"]
    assert sticky_step["env"]["RENDER_OUTCOME"] == "${{ steps.render.outcome }}"
    assert by_name["Render the summary"]["id"] == "render"
    sticky = sticky_step["run"]
    assert "gh api user" in sticky and '.user.login == \\"$me\\"' in sticky


def _run_sticky(tmp_path, token, default_token, body="x\n", write_fails=False, lookup="",
                render_outcome="success"):
    """The sticky step's script against a fake ``gh`` that has no ``/user`` and logs its calls."""
    import yaml

    steps = yaml.safe_load((CLI.parent.parent / "actions" / "report" / "action.yml").read_text(encoding="utf-8"))["runs"]["steps"]
    script = next(s for s in steps if s["name"] == "Sticky pull request comment")["run"]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text('#!/bin/sh\necho "$@" >> "$GH_LOG"\n[ "$2" = user ] && exit 1\n'
                  '[ "$2" = --paginate ] && [ -n "$GH_LOOKUP" ] && { echo 7; [ "$GH_LOOKUP" = fail ] && exit 1; exit 0; }\n'
                  '[ -n "$GH_WRITE_FAILS" ] && [ "$2" = -X ] && exit 1\nexit 0\n', encoding="utf-8")
    gh.chmod(0o755)
    (tmp_path / "summary").mkdir()
    (tmp_path / "summary" / "summary.md").write_text(body, encoding="utf-8")
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "OUT": str(tmp_path), "GH_TOKEN": token, "DEFAULT_TOKEN": default_token,
           "PR": "1", "REPO": "o/r", "GH_LOG": str(tmp_path / "gh.log"), "RENDER_OUTCOME": render_outcome,
           **({"GH_WRITE_FAILS": "1"} if write_fails else {}), **({"GH_LOOKUP": lookup} if lookup else {})}
    done = subprocess.run(["bash", "-o", "pipefail", "-c", script], env=env, capture_output=True, text=True, check=False)
    return done, (tmp_path / "gh.log").read_text(encoding="utf-8") if (tmp_path / "gh.log").exists() else ""


def test_sticky_comment_refuses_a_token_whose_login_is_unreadable(tmp_path):
    done, log = _run_sticky(tmp_path, "app-token", "default-token")
    assert done.returncode == 1 and "POST" not in log and "app installation" in done.stdout


def test_sticky_comment_posts_with_the_default_token(tmp_path):
    done, log = _run_sticky(tmp_path, "default-token", "default-token")
    assert done.returncode == 0 and "POST" in log and "api user" not in log


def test_sticky_comment_that_cannot_be_posted_is_a_warning_not_a_failed_job(tmp_path):
    done, log = _run_sticky(tmp_path, "default-token", "default-token", write_fails=True)
    assert "POST" in log and done.returncode == 0 and "::warning title=dokimi report::" in done.stdout


def test_sticky_comment_lookup_that_fails_after_an_id_posts_nothing(tmp_path):
    done, log = _run_sticky(tmp_path, "default-token", "default-token", lookup="fail")
    assert done.returncode == 0 and "POST" not in log and "PATCH" not in log
    assert "::warning title=dokimi report::the sticky comment lookup failed" in done.stdout


def test_sticky_comment_updates_the_comment_the_lookup_found(tmp_path):
    done, log = _run_sticky(tmp_path, "default-token", "default-token", lookup="ok")
    assert done.returncode == 0 and "PATCH repos/o/r/issues/comments/7" in log and "POST" not in log


def test_sticky_comment_replaces_a_stale_summary_after_render_failure(tmp_path):
    done, log = _run_sticky(tmp_path, "default-token", "default-token", body="old pass\n", lookup="ok",
                            render_outcome="failure")
    assert done.returncode == 0 and "PATCH repos/o/r/issues/comments/7" in log
    comment = (tmp_path / "summary" / "comment.md").read_text(encoding="utf-8")
    assert "could not render" in comment and "old pass" not in comment


def test_sticky_comment_body_stays_below_the_comment_limit(tmp_path):
    done, _ = _run_sticky(tmp_path, "default-token", "default-token", body="| row |\n" * 20000)
    comment = (tmp_path / "summary" / "comment.md").read_text(encoding="utf-8")
    assert done.returncode == 0 and len(comment) < 65536 and "job summary" in comment


def test_a_run_stopped_short_is_not_a_pass(tmp_path):
    _doc(tmp_path, "a.json", "catalog check", verdict="pass")
    _doc(tmp_path, "b.json", "skill routing", status="budget_stopped", reason="spend cap reached")
    out = summarize([str(tmp_path)])
    assert [c["state"] for c in out["checks"]] == ["pass", "budget_stopped"]
    assert out["overall"] == "budget_stopped"
    assert "::warning title=skill routing::budget_stopped: spend cap reached" in render(out, "annotations")
    assert schema_errors("report_summary.v1", out) == []


def test_a_failing_verdict_outranks_a_stopped_status(tmp_path):
    _doc(tmp_path, "a.json", "catalog eval", status="partial", verdict="fail")
    assert summarize([str(tmp_path)])["checks"][0]["state"] == "fail"


def test_an_unpriced_spend_is_not_shown_as_an_amount_or_added_to_the_total(tmp_path):
    _doc(tmp_path, "a.json", "skill routing", cost={"spent_usd": 0.0, "cap_usd": 1.0, "priced": False})
    _doc(tmp_path, "b.json", "repo hits", cost={"spent_usd": 2.0, "cap_usd": 5.0, "priced": True})
    out = summarize([str(tmp_path)])
    md = render(out, "markdown")
    assert out["spent_usd"] is None and "unpriced / 1.0" in md and "2.0 / 5.0" in md and "0.0 / 1.0" not in md


def test_skill_routing_json_leaves_no_remainder_for_an_unpriced_run(tmp_path):
    d, c = _routed_skill(tmp_path)
    code, out, _ = _routing_with_model(tmp_path, d, c, _ARM, unpriced=True)
    doc = json.loads(out)
    assert code == 0 and doc["cost"]["priced"] is False and doc["cost"]["remaining_usd"] is None
    assert doc["cost"]["spent_usd"] == 0.25 and doc["cost"]["calls"] == 2


def test_markdown_lists_each_finding_with_its_location_and_escapes_html(tmp_path):
    doc = cli_output.envelope("repo scan", verdict="fail", subjects=[{"subject": "AGENTS.md", "verdict": "fail", "findings": [
        cli_output.finding("error", "claim", "no <details> | here", "AGENTS.md", 7)]}])
    p = tmp_path / "c.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    md = render(summarize([str(p)]), "markdown")
    assert "| AGENTS.md | repo scan | error | AGENTS.md:7 | claim | no &lt;details&gt; \\| here |" in md


def test_markdown_caps_the_listed_findings(tmp_path):
    findings = [cli_output.finding("warn", "w", f"m{i}", "f.md", i + 1) for i in range(103)]
    doc = cli_output.envelope("repo scan", subjects=[{"subject": "s", "verdict": None, "findings": findings}])
    p = tmp_path / "c.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    md = render(summarize([str(p)]), "markdown")
    assert "| m99 |" in md and "| m100 |" not in md and "3 more findings" in md


def _git_catalog(tmp: Path) -> Path:
    root = _catalog(tmp, broken=True)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(root)]
    subprocess.run([*git[:5], "init", "-q", str(root)], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "base"], check=True)
    (root / "skills" / "alpha" / "SKILL.md").write_text(
        "---\nname: alpha\ndescription: Use for alpha tasks, changed.\n---\nRun the checks.\n", encoding="utf-8")
    return root


def test_catalog_eval_json_leaves_a_skill_outside_the_selection_unjudged(tmp_path):
    root = _git_catalog(tmp_path)
    code, out, _ = _main("catalog", "eval", str(root), "--out-dir", str(tmp_path / "out"), "--changed-from", "HEAD", "--json")
    doc = json.loads(out)
    subjects = {s["subject"]: s for s in doc["subjects"]}
    assert code == 0 and doc["verdict"] == "pass"
    assert subjects["beta"]["verdict"] is None and subjects["beta"]["findings"] == []
    assert subjects["alpha"]["verdict"] == "pass"
    annotations = render(summarize([_write(tmp_path, doc)]), "annotations")
    assert "beta" not in annotations


def _write(tmp: Path, doc: dict) -> str:
    p = tmp / "eval.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    return str(p)


def test_catalog_eval_json_findings_point_at_the_skill_file_under_the_given_root(tmp_path, monkeypatch):
    _catalog(tmp_path, broken=True)
    monkeypatch.chdir(tmp_path)
    code, out, _ = _main("catalog", "eval", "catalog", "--out-dir", str(tmp_path / "out"), "--json")
    doc = json.loads(out)
    files = {f["file"] for s in doc["subjects"] for f in s["findings"]}
    assert code == 1 and files == {"catalog/skills/beta/SKILL.md"}


def test_catalog_eval_json_task_findings_point_at_the_task_definition(tmp_path):
    from dokimi.commands.catalog_eval import _emit

    (tmp_path / "skills" / "alpha").mkdir(parents=True)
    (tmp_path / "skills" / "alpha" / "SKILL.md").write_text("x", encoding="utf-8")
    (tmp_path / "tasks" / "t1").mkdir(parents=True)
    (tmp_path / "tasks" / "t1" / "task.toml").write_text("x", encoding="utf-8")
    row = {"name": "alpha", "evaluation": "no_tasks", "checks": {"status": "pass", "findings": [
        {"level": "warn", "code": "undeclared-task", "message": "m", "path": "tasks/t1"},
        {"level": "warn", "code": "other", "message": "m", "path": "skills/alpha"}]}}
    report = {"status": "pass", "tier": "static", "problems": [], "skills": [row],
              "selection": {"selected": ["alpha"]}}
    out = tmp_path / "out"
    out.mkdir()
    with patch("dokimi.cli_output.emit_leaf") as leaf:
        _emit(report, out, tmp_path)
    files = [f["file"] for f in leaf.call_args.kwargs["subjects"][0]["findings"]]
    assert files == [(tmp_path / "tasks/t1/task.toml").as_posix(), (tmp_path / "skills/alpha/SKILL.md").as_posix()]
