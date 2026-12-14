# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`repo scan --out-dir` writes a run directory (#94 R2, R-7; docs/run-directories.md)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tarfile
from pathlib import Path

import pytest

from dokimi import cli
from dokimi.artifacts import load_artifact
from dokimi.runner.plan import completeness
from tests.cli_refusal import refusal

MANIFEST = """schema: repo_manifest.v1
id: scan-run
source: {url: https://github.com/example/scan-run}
guidance:
  globs: ["**/AGENTS.md"]
"""
#: One claim that holds and one that fails: `scripts/gone.sh` is not in the tree.
NOTES = "# Notes\n\n- Build with `scripts/build.sh`.\n- Clean with `scripts/gone.sh`.\n"


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Path:
    """A repository at ``tmp_path/repo``; cwd is ``tmp_path``, the runs root its ``results/``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    monkeypatch.delenv("DOKIMI_RUN_ID", raising=False)
    root = tmp_path / "repo"
    for rel, text in {".agent-eval/repo-eval.yaml": MANIFEST, "AGENTS.md": NOTES, "scripts/build.sh": "echo hi\n"}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _run(monkeypatch, *argv: str) -> None:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    cli.main()


def _scan(monkeypatch, *flags: str) -> None:
    _run(monkeypatch, "repo", "scan", "repo", *flags)


def _outside_repo(tmp_path: Path) -> list[str]:
    return sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")
                  if "repo" not in p.relative_to(tmp_path).parts)


def _ended(run_dir: Path) -> tuple[dict, dict, dict]:
    return (load_artifact("run", run_dir / "run.json"), load_artifact("plan", run_dir / "plan.v1.json"),
            load_artifact("result", run_dir / "result.v1.json"))


def test_out_dir_holds_run_json_the_plan_the_result_and_the_report(repo, tmp_path, monkeypatch, capsys):
    """docs/run-directories.md, `repo scan`: run.json lists the plan, the result and `repo_readiness.v1.json`; the
    plan's one cell is the scan, `inconclusive` without --fail-on (report only)."""
    _scan(monkeypatch, "--out-dir", "out")

    record, plan, result = _ended(tmp_path / "out")
    assert (record["status"], record["stop"]) == ("complete", None)
    assert record["argv"] == ["repo", "scan", "repo", "--out-dir", "out"]
    assert {(a["kind"], a["path"]) for a in record["artifacts"]} == {
        ("plan", "plan.v1.json"), ("result", "result.v1.json"), ("repo_readiness", "repo_readiness.v1.json")}
    assert [(c["arm"], c["model"], c["task"], c["rep"]) for c in plan["cells"]] == [("scan", None, "scan-run", 1)]
    assert [(p["id"], p["kind"], p["sha"]) for p in plan["subjects"]] == [("scan-run", "repo", None)]
    assert plan["budget"] == {"cells": 1, "agent_calls": 0, "cost_usd": 0}
    assert [(c["status"], c["detail"]) for c in result["cells"]] == [("inconclusive", "1 of 2 claims fail")]
    assert completeness(plan, result).complete
    report = load_artifact("repo_readiness", tmp_path / "out" / "repo_readiness.v1.json")
    assert report["run_id"] == record["run_id"] == plan["run_id"]
    assert {c["claim"]: c["status"] for c in report["claims"]} == {"scripts/build.sh": "ok", "scripts/gone.sh": "fail"}
    assert capsys.readouterr().out.splitlines()[-1] == f"wrote {Path('out') / 'repo_readiness.v1.json'} (run directory out)"


def test_the_plan_pins_a_file_the_default_guidance_imports(repo, tmp_path, monkeypatch):
    """docs/repo-evaluation-contract.md: with the default guidance `scan` "also checks the Markdown files Claude Code
    loads with them", `@` imports included; the plan pins what the scan reads, so an edit of one is another suite."""
    (repo / ".agent-eval/repo-eval.yaml").unlink()
    (repo / "CLAUDE.md").write_text("# Claude\n\n@notes/extra.md\n", encoding="utf-8")
    (repo / "notes").mkdir()
    (repo / "notes/extra.md").write_text("- Build with `scripts/build.sh`.\n", encoding="utf-8")
    _scan(monkeypatch, "--out-dir", "a")
    (repo / "notes/extra.md").write_text("- Build with `scripts/gone.sh`.\n", encoding="utf-8")
    _scan(monkeypatch, "--out-dir", "b")
    a, b = (load_artifact("plan", tmp_path / d / "plan.v1.json")["suites"][0]["hash"] for d in "ab")
    assert "notes/extra.md" in load_artifact("repo_readiness", tmp_path / "b" / "repo_readiness.v1.json")["files"]
    assert a != b


def test_a_pinned_source_pins_the_plans_subject_by_its_commit(repo, tmp_path, monkeypatch):
    """docs/run-directories.md, `repo scan`: the plan's subject is the repository, "`sha` the commit of a pinned
    source"."""
    def git(*argv: str) -> str:
        return subprocess.run(["git", "-C", str(repo), *argv], check=True, capture_output=True, text=True).stdout

    git("init", "-q")
    git("add", "-A")
    git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "init")
    _run(monkeypatch, "repo", "scan", "repo@HEAD", "--out-dir", "out")
    subject = load_artifact("plan", tmp_path / "out" / "plan.v1.json")["subjects"][0]
    assert subject["sha"] == git("rev-parse", "HEAD").strip()


def test_the_plan_pins_the_guidance_content_and_the_trees_paths(repo, tmp_path, monkeypatch):
    """plan.v1: a suite's hash is the "digest of the suite's task/question content" and a subject's fingerprint the
    "digest of the subject's content as the run sees it": an edit of the guidance, another glob and a new file of the
    tree each give another plan; a file outside the guidance leaves the suite as it was."""
    plans = {}

    def scan(name: str) -> None:
        _scan(monkeypatch, "--out-dir", name)
        plan = load_artifact("plan", tmp_path / name / "plan.v1.json")
        plans[name] = (plan["subjects"][0]["fingerprint"], plan["suites"][0]["hash"])

    scan("a")
    scan("same")
    (repo / "AGENTS.md").write_text(NOTES + "- Lint with `scripts/build.sh`.\n", encoding="utf-8")
    scan("edited")
    (repo / ".agent-eval/repo-eval.yaml").write_text(MANIFEST.replace('["**/AGENTS.md"]', '["AGENTS.md"]'),
                                                     encoding="utf-8")
    scan("globs")
    (repo / "scripts/gone.sh").write_text("echo gone\n", encoding="utf-8")
    scan("tree")
    assert plans["a"] == plans["same"]
    assert plans["edited"][0] != plans["a"][0] and plans["edited"][1] != plans["a"][1]
    assert plans["globs"][1] != plans["edited"][1]
    assert plans["tree"][0] != plans["globs"][0] and plans["tree"][1] == plans["globs"][1]
    assert load_artifact("plan", tmp_path / "a" / "plan.v1.json")["suites"][0]["reasons"] == [".agent-eval/repo-eval.yaml"]


def test_without_out_dir_the_text_and_the_json_are_as_before_and_nothing_is_written(repo, tmp_path, monkeypatch,
                                                                                      capsys):
    """The task (#94 R-7): "keep the plain stdout/--json behaviour unchanged"; with --out-dir the text gets one line."""
    _scan(monkeypatch)
    plain = capsys.readouterr().out
    _scan(monkeypatch, "--json")
    doc = json.loads(capsys.readouterr().out)
    assert _outside_repo(tmp_path) == []
    assert "artifacts" not in doc or doc["artifacts"] is None
    assert "wrote" not in plain and "run directory" not in plain

    _scan(monkeypatch, "--out-dir", "out")
    assert capsys.readouterr().out.splitlines()[:-1] == plain.splitlines()


def test_json_with_out_dir_names_the_report_and_carries_it_under_data(repo, tmp_path, monkeypatch, capsys):
    """docs/run-directories.md, `repo scan`: with `--json` the document's `artifacts` name the report."""
    _scan(monkeypatch, "--out-dir", "out", "--json")
    doc = json.loads(capsys.readouterr().out)
    saved = tmp_path / "out" / "repo_readiness.v1.json"
    assert doc["artifacts"] == {"out": str(Path("out") / "repo_readiness.v1.json")}
    assert doc["data"] == json.loads(saved.read_text(encoding="utf-8"))


def test_out_with_out_dir_gets_a_copy_written_after_the_run_ended(repo, tmp_path, monkeypatch, capsys):
    """docs/run-directories.md, `repo scan`: "`--out FILE` gets a copy of the report"; run.json lists only the
    run's own file."""
    _scan(monkeypatch, "--out-dir", "out", "--out", "copy.json", "--json")
    doc = json.loads(capsys.readouterr().out)
    assert doc["artifacts"] == {"out": str(Path("out") / "repo_readiness.v1.json"), "copy": "copy.json"}
    copy = (tmp_path / "copy.json").read_text(encoding="utf-8")
    assert copy == (tmp_path / "out" / "repo_readiness.v1.json").read_text(encoding="utf-8")
    assert "copy.json" not in {a["path"] for a in load_artifact("run", tmp_path / "out" / "run.json")["artifacts"]}
    _scan(monkeypatch, "--out-dir", "text", "--out", "text.json")
    assert capsys.readouterr().out.splitlines()[-2:] == [
        "wrote text.json", f"wrote {Path('text') / 'repo_readiness.v1.json'} (run directory text)"]


@pytest.mark.parametrize("notes, code, status", [(NOTES, 1, "fail"), ("# Notes\n\n- Build with `scripts/build.sh`.\n", 0, "pass")])
def test_under_the_gate_the_cell_is_its_verdict_and_the_run_complete(repo, tmp_path, monkeypatch, notes, code, status):
    """docs/run-directories.md, `repo scan`: under `--fail-on fail` the cell is `pass` or `fail` as the gate goes;
    a run that "calls `sys.exit` with 0, 1 (a failed verdict)" ends as its cells say: `complete`."""
    (repo / "AGENTS.md").write_text(notes, encoding="utf-8")
    with refusal() as out:
        _scan(monkeypatch, "--out-dir", "out", "--fail-on", "fail")
    assert out.code == code
    record, _, result = _ended(tmp_path / "out")
    assert record["status"] == "complete"
    assert [c["status"] for c in result["cells"]] == [status]


def test_the_cells_detail_names_the_known_failures_and_an_unmerged_static(repo, tmp_path, monkeypatch):
    """docs/run-directories.md, `repo scan`: the cell's detail says what the verdict and the exit code read: a failing
    claim the baseline holds passes the gate, and a --static output not merged exits 1 without it."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-a")
    _scan(monkeypatch, "--out-dir", "results/run-a")
    monkeypatch.delenv("DOKIMI_RUN_ID")
    _run(monkeypatch, "runs", "baseline", "save", "main", "run-a")
    _scan(monkeypatch, "--out-dir", "known", "--fail-on", "fail", "--baseline", "baseline:main")
    (tmp_path / "static.json").write_text("{}", encoding="utf-8")
    with refusal() as out:
        _scan(monkeypatch, "--out-dir", "static", "--static", "static.json")
    assert out.code == 1 and "--static output not merged" in out.err
    cells = {d: _ended(tmp_path / d)[2]["cells"][0] for d in ("known", "static")}
    assert (cells["known"]["status"], cells["known"]["detail"]) == ("pass", "1 of 2 claims fail, 1 known from the baseline")
    assert (cells["static"]["status"], cells["static"]["detail"]) == (
        "inconclusive", "1 of 2 claims fail; --static output not merged")


def test_a_scan_that_raises_ends_the_run_failed_with_the_error(repo, tmp_path, monkeypatch):
    """docs/run-directories.md, "How a run ends": a run that "raises any other error" is `failed`, `error`;
    `repo scan --typecheck` still exits 2 with its message."""
    from dokimi.repos.l0.typecheck import TypecheckError

    def broken(*a, **k):
        raise TypecheckError("mypy is not installed")

    monkeypatch.setattr("dokimi.repos.l0.scan_repo", broken)
    with refusal() as out:
        _scan(monkeypatch, "--out-dir", "out")
    assert out.code == 2 and "✗ repo scan --typecheck: mypy is not installed" in out.err
    record, _, result = _ended(tmp_path / "out")
    assert record["status"] == "failed"
    assert record["stop"] == {"reason": "error", "detail": "TypecheckError: mypy is not installed"}
    assert [c["status"] for c in result["cells"]] == ["not_run"]
    assert not (tmp_path / "out" / "repo_readiness.v1.json").exists()


@pytest.mark.parametrize("argv, message", [
    (["--out", "taken/report.json"], "--out taken/report.json is in a run directory"),
    (["--out", "."], "--out . holds the run directory out"),
    (["--baseline", "missing.json"], "--baseline"),
])
def test_a_bad_copy_or_baseline_is_refused_before_the_scan(repo, tmp_path, monkeypatch, argv, message):
    """docs/run-directories.md, `repo scan`: a `--out` in a run directory or holding `DIR`, and a `--baseline` that
    cannot be read, are refused (exit 2) "before the scan": no run directory is made."""
    (tmp_path / "taken").mkdir()
    (tmp_path / "taken" / "run.json").write_text("{}", encoding="utf-8")
    scanned = []
    monkeypatch.setattr("dokimi.repos.l0.scan_repo", lambda *a, **k: scanned.append(a))
    with refusal() as out:
        _scan(monkeypatch, "--out-dir", "out", *argv)
    assert out.code == 2 and message in out.err
    assert scanned == [] and not (tmp_path / "out").exists()


@pytest.mark.parametrize("copy", ["afile/x.json", "ro/x.json", "adir"])
def test_a_copy_that_cannot_be_written_is_refused_before_the_scan(repo, tmp_path, monkeypatch, copy):
    """docs/run-directories.md, `repo scan`: a `--out` "that cannot be written (a directory, a parent that is a
    file or takes no write)" is refused (exit 2) before the scan."""
    (tmp_path / "afile").write_text("x", encoding="utf-8")
    (tmp_path / "adir").mkdir()
    (tmp_path / "ro").mkdir()
    (tmp_path / "ro").chmod(0o555)
    if copy.startswith("ro/") and os.access(tmp_path / "ro", os.W_OK):
        pytest.skip("a read-only directory takes a write here (root, or Windows)")
    scanned = []
    monkeypatch.setattr("dokimi.repos.l0.scan_repo", lambda *a, **k: scanned.append(a))
    try:
        with refusal() as out:
            _scan(monkeypatch, "--out-dir", "out", "--out", copy)
    finally:
        (tmp_path / "ro").chmod(0o755)
    assert out.code == 2 and f"cannot write {copy}" in out.err
    assert scanned == [] and not (tmp_path / "out").exists()


def test_a_taken_out_dir_is_refused_and_left_as_it_was(repo, tmp_path, monkeypatch):
    """docs/run-directories.md: "The directory must not exist yet, or be empty"."""
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "notes.txt").write_text("mine", encoding="utf-8")
    with refusal() as out:
        _scan(monkeypatch, "--out-dir", "out")
    assert out.code == 2 and "run directory out already exists" in out.err
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["notes.txt"]


def test_runs_list_show_export_and_rm_treat_the_directory_as_one_run(repo, tmp_path, monkeypatch, capsysbinary):
    """docs/run-directories.md: artifacts "carry the run's envelope like any artifact, so runs list groups them,
    with run.json, as one run"; docs/runs.md: `runs export RUN` bundles one run directory."""
    for run_id in ("run-a", "run-b"):
        monkeypatch.setenv("DOKIMI_RUN_ID", run_id)
        _scan(monkeypatch, "--out-dir", f"results/{run_id}")
    monkeypatch.delenv("DOKIMI_RUN_ID")
    capsysbinary.readouterr()
    run_a = tmp_path / "results" / "run-a"

    def out(*argv: str) -> bytes:
        _run(monkeypatch, "runs", *argv)
        return capsysbinary.readouterr().out

    assert sorted(r["run_id"] for r in json.loads(out("list", "--json"))["data"]["runs"]) == ["run-a", "run-b"]
    assert sorted(a["path"] for a in json.loads(out("show", "run-a", "--json"))["data"]["artifacts"]) == [
        "run-a/plan.v1.json", "run-a/repo_readiness.v1.json", "run-a/result.v1.json", "run-a/run.json"]
    with tarfile.open(fileobj=io.BytesIO(out("export", "run-a")), mode="r:gz") as bundle:
        assert {Path(n).name for n in bundle.getnames()} == {"bundle.json", "run.json", "plan.v1.json", "result.v1.json",
                                                             "repo_readiness.v1.json"}
    out("rm", "run-a")
    assert list(run_a.iterdir()) == []  # the directory is free again
    assert (tmp_path / "results" / "run-b" / "run.json").is_file()


def test_a_baseline_name_reads_the_report_of_the_run_directory(repo, tmp_path, monkeypatch, capsys):
    """docs/runs.md: `repo scan --baseline` takes `baseline:NAME`, "the `repo_readiness.v1` report" of its run."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-a")
    _scan(monkeypatch, "--out-dir", "results/run-a")
    monkeypatch.delenv("DOKIMI_RUN_ID")
    _run(monkeypatch, "runs", "baseline", "save", "main", "run-a")
    capsys.readouterr()

    _scan(monkeypatch, "--baseline", "baseline:main", "--json")
    base = json.loads(capsys.readouterr().out)["data"]["baseline"]
    assert (base["source"], base["known"], base["new"]) == ("results/run-a/repo_readiness.v1.json", 1, 0)


def test_the_plans_grader_pins_the_applied_scan_settings(repo, tmp_path, monkeypatch):
    """docs/run-directories.md, `repo scan`: the grader's digest pins the scan settings applied (#1916 review): with
    `identifiers = "fail"` an unknown name fails the gate where `"unresolved"` leaves it open, so the two are two
    plans; a comment in the file moves the `[[ignore]]` but applies the same settings, and leaves the plan as it was."""
    config = repo / ".github/dokimi/scan.toml"
    config.parent.mkdir(parents=True)
    digests = {}
    ignore = '[[ignore]]\npattern = "x*"\nreason = "r"\n'
    for name, text in {"unresolved": 'identifiers = "unresolved"\n', "comment": '# ok\nidentifiers = "unresolved"\n',
                       "fail": 'identifiers = "fail"\n'}.items():
        config.write_text(text + ignore, encoding="utf-8")
        _scan(monkeypatch, "--out-dir", name)
        digests[name] = load_artifact("plan", tmp_path / name / "plan.v1.json")["grader"]["digest"]
    assert digests["unresolved"] == digests["comment"] != digests["fail"]
    assert digests["fail"].startswith("sha256:")


def test_the_plans_grader_pins_static_baseline_and_typecheck(repo, tmp_path, monkeypatch):
    """docs/run-directories.md, `repo scan`: the grader's digest also pins a `--static` document, a `--baseline`
    report and the `--typecheck` tool, which settle or add claims (#1916 review): another document or flag is
    another plan, the same document again the same plan."""
    def static(status: str) -> str:
        path = tmp_path / f"static-{status}.json"
        path.write_text(json.dumps({"schema": "repo_static.v1", "claims": [
            {"file": "AGENTS.md", "line": 3, "kind": "path", "claim": "scripts/x.sh", "status": status, "why": "w"}]}),
            encoding="utf-8")
        return str(path)

    runs = {"plain": [], "ok": ["--static", static("ok")], "ok-again": ["--static", static("ok")],
            "fail": ["--static", static("fail")], "baseline": ["--baseline", "plain/repo_readiness.v1.json"],
            "typecheck": ["--typecheck"]}
    digests = {}
    for name, flags in runs.items():
        _scan(monkeypatch, "--out-dir", name, *flags)
        digests[name] = load_artifact("plan", tmp_path / name / "plan.v1.json")["grader"]["digest"]
    assert digests["ok"] == digests["ok-again"]
    assert len({digests[n] for n in ("plain", "ok", "fail", "baseline", "typecheck")}) == 5


def _gated(monkeypatch, out: str, *flags: str) -> tuple[str, str]:
    """The cell's status and the result's plan digest of `repo scan repo --fail-on fail --out-dir OUT`."""
    with contextlib.suppress(SystemExit):
        _scan(monkeypatch, "--fail-on", "fail", "--out-dir", out, *flags)
    result = load_artifact("result", Path(out) / "result.v1.json")
    return result["cells"][0]["status"], result["plan_digest"]


@pytest.mark.parametrize(("notes", "one", "other"), [
    ("- Run `make missing` to build.\n", MANIFEST + "build_systems: [make]\n", MANIFEST + "build_systems: [cmake]\n"),
    ("- See [the notes](https://github.com/example/scan-run/blob/main/nowhere.md).\n", MANIFEST,
     MANIFEST.replace("example/scan-run", "example/other")),
], ids=["build_systems", "source"])
def test_the_plans_grader_pins_the_manifests_build_systems_and_source(repo, tmp_path, monkeypatch, notes, one, other):
    """A scan that fails under one manifest and passes under the other is two plans: the build systems pick the
    adapters that check a `make` target, the source URL which links name the repository's own files (#1916 review).
    The --manifest-file lies outside the tree, so the tree does not pin it."""
    (repo / "AGENTS.md").write_text(notes, encoding="utf-8")
    (repo / "Makefile").write_text("all:\n", encoding="utf-8")
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(one, encoding="utf-8")
    failed = _gated(monkeypatch, "one", "--manifest-file", str(manifest))
    manifest.write_text(other, encoding="utf-8")
    passed = _gated(monkeypatch, "other", "--manifest-file", str(manifest))
    assert (failed[0], passed[0]) == ("fail", "pass")
    assert failed[1] != passed[1]


def test_the_plans_subject_pins_the_content_of_a_file_outside_the_guidance(repo, tmp_path, monkeypatch):
    """plan.v1: a subject's fingerprint is the "digest of the subject's content as the run sees it": a Makefile
    edit that turns a `make` claim from pass to fail is another plan for a tree with no commit (#1916 review)."""
    (repo / "AGENTS.md").write_text("- Run `make missing` to build.\n", encoding="utf-8")
    (repo / ".agent-eval/repo-eval.yaml").write_text(MANIFEST + "build_systems: [make]\n", encoding="utf-8")
    (repo / "Makefile").write_text("missing:\n\techo hi\n", encoding="utf-8")
    passed = _gated(monkeypatch, "has")
    (repo / "Makefile").write_text("all:\n", encoding="utf-8")
    failed = _gated(monkeypatch, "lacks")
    assert (passed[0], failed[0]) == ("pass", "fail")
    assert passed[1] != failed[1]
