# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`content novelty analyze --out-dir` writes a run directory (#94 R2, R-7; docs/run-directories.md)."""

from __future__ import annotations

import io
import json
import os
import re
import tarfile
from pathlib import Path

import pytest

from dokimi import cli
from dokimi.artifacts import load_artifact
from dokimi.metrics.usage import UsageRecord
from dokimi.novelty import cost as novelty_cost
from dokimi.novelty.client import LLMClient, SpendCap
from dokimi.novelty.retest import load_runs
from dokimi.runner.plan import completeness
from tests.cli_refusal import refusal
from tests.novelty_scripted import SKILL, _scripted


@pytest.fixture
def skill(tmp_path, monkeypatch) -> Path:
    """A skill at ``tmp_path/accel-tuning``; cwd is ``tmp_path``, the runs root its ``results/``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    monkeypatch.delenv("DOKIMI_RUN_ID", raising=False)
    monkeypatch.delenv("DOKIMI_RESPONSE_CACHE", raising=False)
    path = tmp_path / "accel-tuning" / "SKILL.md"
    path.parent.mkdir()
    path.write_text(SKILL, encoding="utf-8")
    return path.parent


def _models(monkeypatch, cost_of=lambda prompt: 0.0, answerer_provider: str = "openai") -> list[str]:
    """The scripted extractor, answerer (of ``answerer_provider``) and judge under one 1 USD cap, each reply
    billed ``cost_of(prompt)``; returns the prompts they are sent."""
    sent: list[str] = []
    base = _scripted("informed")

    def transport(prompt, system=None):
        sent.append(prompt)
        reply, _usage = base(prompt, system)
        return reply, UsageRecord(cost_usd=cost_of(prompt))

    cap = SpendCap(limit_usd=1.0)
    clients = tuple(LLMClient(model=f"{role}-m", role=role, transport=transport, cap=cap,
                              provider=answerer_provider if role == "answerer" else "openai")
                    for role in ("extractor", "answerer", "judge"))
    monkeypatch.setattr(novelty_cost, "clients", lambda args: clients)
    return sent


def _answers_cost(prompt):
    # Each probe answer is 0.6 USD under the 1 USD cap: two fit, the third is refused.
    return 0.6 if prompt.startswith(("Reference material:", "Question:")) else 0.0


def _run(monkeypatch, *argv: str) -> None:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    cli.main()


def _analyze(monkeypatch, *flags: str) -> None:
    _run(monkeypatch, "content", "novelty", "analyze", "--artifact", "skill:accel-tuning", "--model", "m",
         "--concurrency", "1", *flags)


def _ended(run_dir: Path) -> tuple[dict, dict, dict]:
    return (load_artifact("run", run_dir / "run.json"), load_artifact("plan", run_dir / "plan.v1.json"),
            load_artifact("result", run_dir / "result.v1.json"))


def _files(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def test_out_dir_holds_run_json_the_plan_the_result_and_the_analysis(skill, tmp_path, monkeypatch, capsys):
    """docs/run-directories.md, `content novelty analyze`: the layout, one cell per arm, `inconclusive`."""
    _models(monkeypatch)
    _analyze(monkeypatch, "--out-dir", "out")
    out = tmp_path / "out"
    assert _files(out) == ["annotated.html", "novelty.v1.atom_verdicts.json", "novelty.v1.atoms.json",
                           "novelty.v1.json", "novelty.v1.md", "plan.v1.json", "result.v1.json", "run.json"]
    run, plan, result = _ended(out)
    assert (run["status"], run["stop"]) == ("complete", None)
    assert sorted((a["kind"], a["path"]) for a in run["artifacts"]) == [
        ("novelty", "novelty.v1.json"), ("novelty_atoms", "novelty.v1.atom_verdicts.json"),
        ("plan", "plan.v1.json"), ("result", "result.v1.json")]
    assert [(c["arm"], c["model"], c["task"]) for c in plan["cells"]] == [
        ("no_artifact", "openai/answerer-m", "skill:accel-tuning"),
        ("full", "openai/answerer-m", "skill:accel-tuning")]
    novelty = load_artifact("novelty", out / "novelty.v1.json")
    for cell in result["cells"]:  # the scripted answerer answers every probe of both arms
        assert cell["status"] == "inconclusive" and re.fullmatch(r"([1-9]\d*) of \1 probes answered", cell["detail"])
    assert completeness(plan, result).complete
    assert novelty["run_id"] == run["run_id"] == plan["run_id"]
    printed = capsys.readouterr().out
    assert f"OK Saved novelty artifact: {Path('out') / 'novelty.v1.json'}" in printed
    assert f"OK Saved atoms:            {Path('out') / 'novelty.v1.atoms.json'}" in printed


def test_an_arm_that_answered_no_probe_is_infra_error(skill, tmp_path, monkeypatch):
    """docs/run-directories.md, `content novelty analyze`: an arm whose answers all failed is `infra_error`, and
    the run, exit 1, `incomplete` by its cells."""
    base = _scripted("informed")

    def failing_full_arm(prompt, system=None):
        if prompt.startswith("Reference material:"):  # the full arm's answers carry the artifact
            raise RuntimeError("the provider broke")
        return base(prompt, system)

    clients = tuple(LLMClient(model=f"{role}-m", role=role, transport=failing_full_arm)
                    for role in ("extractor", "answerer", "judge"))
    monkeypatch.setattr(novelty_cost, "clients", lambda args: clients)
    with refusal() as out:
        _analyze(monkeypatch, "--out-dir", "out")
    assert out.code == 1  # the failed calls, as without --out-dir
    run, plan, result = _ended(tmp_path / "out")
    statuses = {c["cell_id"]: (c["status"], c["detail"]) for c in result["cells"]}
    arms = {c["arm"]: statuses[c["cell_id"]] for c in plan["cells"]}
    assert arms["full"][0] == "infra_error" and arms["full"][1].startswith("0 of ")
    assert arms["no_artifact"][0] == "inconclusive"
    assert (run["status"], run["stop"]) == ("incomplete", None)  # by its cells: infra_error is not measured


def test_an_analysis_with_nothing_to_measure_is_inconclusive_not_infra_error(skill, tmp_path, monkeypatch):
    """docs/run-directories.md, `content novelty analyze`: an arm with no probe failed nothing."""
    base = _scripted("informed")

    def no_atoms(prompt, system=None):
        return ("[]", None) if "Extract the checkable knowledge" in prompt else base(prompt, system)

    clients = tuple(LLMClient(model=f"{role}-m", role=role, transport=no_atoms)
                    for role in ("extractor", "answerer", "judge"))
    monkeypatch.setattr(novelty_cost, "clients", lambda args: clients)
    _analyze(monkeypatch, "--out-dir", "out")  # exit 0: no call failed
    run, _plan, result = _ended(tmp_path / "out")
    assert [(c["status"], c["detail"]) for c in result["cells"]] == [("inconclusive", "0 of 0 probes answered")] * 2
    assert (run["status"], run["stop"]) == ("complete", None)


def test_a_capped_run_ends_incomplete_with_its_partial_file_inside(skill, tmp_path, monkeypatch):
    """docs/run-directories.md, `content novelty analyze`: a --max-usd stop keeps novelty.v1.partial.json, exit 3."""
    _models(monkeypatch, _answers_cost)
    with refusal() as out:
        _analyze(monkeypatch, "--out-dir", "out", "--max-usd", "1")
    assert out.code == 3
    run_dir = tmp_path / "out"
    assert f"the partial result is in {Path('out') / 'novelty.v1.partial.json'}" in out.err
    assert _files(run_dir) == ["novelty.v1.partial.json", "plan.v1.json", "result.v1.json", "run.json"]
    run, plan, result = _ended(run_dir)
    assert run["status"] == "incomplete" and run["stop"]["reason"] == "spend_cap"
    assert run["stop"]["detail"].startswith("--max-usd stopped the probes with 2 of ")
    assert sorted((a["kind"], a["path"]) for a in run["artifacts"]) == [
        ("plan", "plan.v1.json"), ("result", "result.v1.json")]  # the partial file is no artifact runs reads
    assert [c["status"] for c in result["cells"]] == ["not_run", "not_run"]
    assert all("(spend_cap)" in c["detail"] for c in result["cells"])
    assert not completeness(plan, result).complete
    partial = json.loads((run_dir / "novelty.v1.partial.json").read_text(encoding="utf-8"))
    assert partial["status"] == "partial" and partial["partial"]["stage"] == "measurement"


def test_a_stop_of_another_kind_ends_the_run_by_its_cells(skill, tmp_path, monkeypatch):
    """docs/run-directories.md, "How a run ends": Ctrl-C is `incomplete`, `interrupted`, the cells `not_run`."""
    base = _scripted("informed")

    def interrupted(prompt, system=None):
        if prompt.startswith("Question:"):
            raise KeyboardInterrupt
        return base(prompt, system)

    clients = tuple(LLMClient(model=f"{role}-m", role=role, transport=interrupted)
                    for role in ("extractor", "answerer", "judge"))
    monkeypatch.setattr(novelty_cost, "clients", lambda args: clients)
    with pytest.raises(KeyboardInterrupt):
        _analyze(monkeypatch, "--out-dir", "out")
    run, _plan, result = _ended(tmp_path / "out")
    assert (run["status"], run["stop"]["reason"]) == ("incomplete", "interrupted")
    assert [c["status"] for c in result["cells"]] == ["not_run", "not_run"]


def test_without_out_dir_the_files_go_where_they_went(skill, tmp_path, monkeypatch, capsys):
    """The task's "keep the current output paths without --out-dir": results/novelty/<artifact>, no run.json."""
    _models(monkeypatch)
    _analyze(monkeypatch)
    home = tmp_path / "results" / "novelty" / "skill-accel-tuning"
    assert _files(home) == ["annotated.html", "novelty.atom_verdicts.json", "novelty.atoms.json",
                            "novelty.json", "novelty.md"]
    assert not list(tmp_path.rglob("run.json"))
    assert f"OK Saved novelty artifact: {home.relative_to(tmp_path) / 'novelty.json'}" in capsys.readouterr().out


def test_out_with_out_dir_gets_a_copy_and_the_json_document_names_both(skill, tmp_path, monkeypatch, capsys):
    """docs/run-directories.md, `content novelty analyze`: --out gets a copy once the run has ended."""
    _models(monkeypatch)
    _analyze(monkeypatch, "--out-dir", "out", "--out", "copies/novelty.json", "--json")
    document = json.loads(capsys.readouterr().out)
    assert document["artifacts"] == {"out": str(Path("out") / "novelty.v1.json"),
                                     "copy": str(Path("copies") / "novelty.json")}
    copy = tmp_path / "copies" / "novelty.json"
    assert copy.read_bytes() == (tmp_path / "out" / "novelty.v1.json").read_bytes()
    assert _files(tmp_path / "copies") == ["novelty.json"]  # the sidecars stay in the run directory
    assert load_artifact("run", tmp_path / "out" / "run.json")["status"] == "complete"


@pytest.mark.skipif(os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0,
                    reason="a read-only file is still writable here")
def test_a_read_only_out_file_the_check_lets_through_gets_the_copy(skill, tmp_path, monkeypatch):
    """docs/run-directories.md: a --out that cannot be written is refused before the first call; a read-only
    file in a writable directory can be (the copy replaces it, as tools preference's and repo scan's do)."""
    _models(monkeypatch)
    copy = tmp_path / "copies" / "novelty.json"
    copy.parent.mkdir()
    copy.write_text("old", encoding="utf-8")
    copy.chmod(0o444)
    _analyze(monkeypatch, "--out-dir", "out", "--out", "copies/novelty.json")
    assert copy.read_bytes() == (tmp_path / "out" / "novelty.v1.json").read_bytes()


@pytest.mark.parametrize(("argv", "message"), [
    (["--out-dir", "taken"], "run directory taken already exists"),
    (["--out-dir", "out", "--out", "out/novelty.json"], "--out out/novelty.json is in a run directory"),
    (["--out-dir", "elsewhere/out", "--out", "elsewhere"], "--out elsewhere holds the run directory"),
    (["--out-dir", "out", "--out", "a-run/novelty.json"], "--out a-run/novelty.json is in a run directory"),
    (["--out-dir", "out", "--judge-model", "answerer-m"], "is the answering model"),
])
def test_a_taken_directory_a_bad_copy_or_a_self_judge_is_refused_before_any_call(skill, tmp_path, monkeypatch,
                                                                                  argv, message):
    """docs/run-directories.md: a taken directory and a copy in a run directory are refused (exit 2) before
    anything is written; a self-judge, as analyze refuses it, before the directory is made."""
    sent = _models(monkeypatch)
    (tmp_path / "taken").mkdir()
    (tmp_path / "taken" / "notes.txt").write_text("mine", encoding="utf-8")
    (tmp_path / "a-run").mkdir()
    (tmp_path / "a-run" / "run.json").write_text("{}", encoding="utf-8")
    if "--judge-model" in argv:  # the scripted clients stand in for the flags: make the judge the answerer
        clients = novelty_cost.clients(None)
        monkeypatch.setattr(novelty_cost, "clients", lambda args: (clients[0], clients[1], clients[1]))
    with refusal() as out:
        _analyze(monkeypatch, *argv)
    assert out.code == 2 and message in out.err
    assert sent == []
    assert not (tmp_path / "out").exists() and not (tmp_path / "elsewhere").exists()
    assert _files(tmp_path / "taken") == ["notes.txt"]


def test_runs_list_show_export_and_rm_treat_the_directory_as_one_run(skill, tmp_path, monkeypatch, capsysbinary):
    """docs/run-directories.md: artifacts "carry the run's envelope like any artifact, so runs list groups them,
    with run.json, as one run"; docs/runs.md: `runs export RUN` bundles one run directory."""
    _models(monkeypatch)
    for run_id in ("run-a", "run-b"):
        monkeypatch.setenv("DOKIMI_RUN_ID", run_id)
        _analyze(monkeypatch, "--out-dir", f"results/{run_id}")
    monkeypatch.delenv("DOKIMI_RUN_ID")
    capsysbinary.readouterr()
    run_a = tmp_path / "results" / "run-a"

    def out(*argv: str) -> bytes:
        _run(monkeypatch, "runs", *argv)
        return capsysbinary.readouterr().out

    assert sorted(r["run_id"] for r in json.loads(out("list", "--json"))["data"]["runs"]) == ["run-a", "run-b"]
    assert sorted(a["path"] for a in json.loads(out("show", "run-a", "--json"))["data"]["artifacts"]) == [
        "run-a/novelty.v1.atom_verdicts.json", "run-a/novelty.v1.json", "run-a/plan.v1.json",
        "run-a/result.v1.json", "run-a/run.json"]
    with tarfile.open(fileobj=io.BytesIO(out("export", "run-a")), mode="r:gz") as bundle:
        assert {"run.json", "plan.v1.json", "result.v1.json", "novelty.v1.json",
                "novelty.v1.atom_verdicts.json"} <= {Path(n).name for n in bundle.getnames()}
    out("rm", "run-a")
    # docs/run-directories.md, `content novelty analyze`: rm takes the run's artifacts and the report beside
    # novelty.v1.json; the files with no artifact kind are no run's, so they stay
    assert _files(run_a) == ["annotated.html", "novelty.v1.atoms.json"]
    assert (tmp_path / "results" / "run-b" / "run.json").is_file()


def test_runs_list_show_and_export_take_a_capped_run_as_its_record_plan_and_result(skill, tmp_path, monkeypatch,
                                                                                  capsysbinary):
    """docs/run-directories.md, `content novelty analyze`: run.json does not list the partial file, so `runs`
    takes the stopped run as one run and `runs export` bundles it."""
    _models(monkeypatch, _answers_cost)
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-cap")
    with refusal() as stopped:
        _analyze(monkeypatch, "--out-dir", "results/run-cap", "--max-usd", "1")
    assert stopped.code == 3
    monkeypatch.delenv("DOKIMI_RUN_ID")
    capsysbinary.readouterr()

    def out(*argv: str) -> bytes:
        _run(monkeypatch, "runs", *argv)
        return capsysbinary.readouterr().out

    assert [r["run_id"] for r in json.loads(out("list", "--json"))["data"]["runs"]] == ["run-cap"]
    assert sorted(a["path"] for a in json.loads(out("show", "run-cap", "--json"))["data"]["artifacts"]) == [
        "run-cap/plan.v1.json", "run-cap/result.v1.json", "run-cap/run.json"]
    with tarfile.open(fileobj=io.BytesIO(out("export", "run-cap")), mode="r:gz") as bundle:
        assert {Path(n).name for n in bundle.getnames()} == {"bundle.json", "run.json", "plan.v1.json",
                                                             "result.v1.json"}


def test_retest_reads_the_analysis_of_a_run_directory_and_not_its_partial_file(skill, tmp_path, monkeypatch):
    """docs/skill-novelty.md, retest: a directory is searched for `novelty.json` and `novelty.v1.json`."""
    _models(monkeypatch)
    _analyze(monkeypatch, "--out-dir", "runs/a/accel-tuning")
    _models(monkeypatch, _answers_cost)
    with refusal():
        _analyze(monkeypatch, "--out-dir", "runs/b/accel-tuning", "--max-usd", "1")
    assert list(load_runs(tmp_path / "runs" / "a")) == ["skill:accel-tuning"]
    with pytest.raises(Exception, match="no novelty.json or novelty.v1.json under"):
        load_runs(tmp_path / "runs" / "b")


def test_the_plan_pins_the_artifact_the_extractor_settings_and_the_judge(skill, tmp_path, monkeypatch):
    """plan.v1: the subject's fingerprint is the digest of its content as the run sees it; the suite's hash and
    the grader's digest change with what decides the probes and the verdicts."""
    def plan(name: str, *flags: str) -> dict:
        _models(monkeypatch)
        _analyze(monkeypatch, "--out-dir", name, *flags)
        return load_artifact("plan", tmp_path / name / "plan.v1.json")

    first = plan("first")
    again = plan("again")
    assert (first["subjects"], first["suites"], first["grader"]) == (again["subjects"], again["suites"],
                                                                      again["grader"])
    seeded = plan("seeded", "--seed", "7")
    assert seeded["suites"][0]["hash"] != first["suites"][0]["hash"]
    assert seeded["subjects"] == first["subjects"] and seeded["grader"] == first["grader"]
    (skill / "SKILL.md").write_text(SKILL + "\nOne more line.\n", encoding="utf-8")
    edited = plan("edited")
    assert edited["subjects"][0]["fingerprint"] != first["subjects"][0]["fingerprint"]
    assert edited["suites"][0]["hash"] != first["suites"][0]["hash"]
    assert plan("majority", "--judge-aggregate", "unanimous")["grader"]["digest"] != first["grader"]["digest"]


def test_the_answerer_s_provider_is_part_of_the_plan_s_cells_and_digest(skill, tmp_path, monkeypatch):
    """#1944 review: one model id under another provider is another answerer, so another measurement."""
    def plan(name: str, provider: str) -> tuple[dict, str]:
        _models(monkeypatch, answerer_provider=provider)
        _analyze(monkeypatch, "--out-dir", name)
        return (load_artifact("plan", tmp_path / name / "plan.v1.json"),
                load_artifact("result", tmp_path / name / "result.v1.json")["plan_digest"])

    (api, api_digest), (cli_plan, cli_digest) = plan("api", "anthropic"), plan("cli", "claude-cli")
    assert api["models"] == ["anthropic/answerer-m"] and cli_plan["models"] == ["claude-cli/answerer-m"]
    assert {c["model"] for c in cli_plan["cells"]} == {"claude-cli/answerer-m"}
    assert not {c["cell_id"] for c in api["cells"]} & {c["cell_id"] for c in cli_plan["cells"]}
    assert api_digest != cli_digest


def test_the_skill_s_name_and_description_are_part_of_the_suite_and_the_plan_digest(skill, tmp_path, monkeypatch):
    """#1944 review: the extractor is sent the skill's name and description and the shortened candidates keep
    its frontmatter, so a skill whose body is the same under another description is another measurement."""
    def plan(name: str) -> tuple[dict, str]:
        _models(monkeypatch)
        _analyze(monkeypatch, "--out-dir", name)
        return (load_artifact("plan", tmp_path / name / "plan.v1.json"),
                load_artifact("result", tmp_path / name / "result.v1.json")["plan_digest"])

    first, first_digest = plan("first")
    (skill / "SKILL.md").write_text(SKILL.replace("for training runs", "for inference"), encoding="utf-8")
    described, described_digest = plan("described")
    assert described["subjects"] == first["subjects"]  # the measured body is the same
    assert described["suites"][0]["hash"] != first["suites"][0]["hash"]
    assert described_digest != first_digest
