# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``--json`` on ``repo reach`` (#94 F2 slice, Z2): the dry-run plan, the probe's payload with its cost, a failed
scenario (exit 1), a failed run, an input error's ``next``, and ``--from`` of a saved probe. Each comes through the
CLI entry point. The harness run, the save and the matrix are mocked; no harness starts and no test spends money.

Part of #94.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from dokimi import cli

REACH = ["repo", "reach"]


def _repo(tmp_path: Path) -> Path:
    """A small tree with a guidance file at the root and in a subdirectory, and its manifest."""
    root = tmp_path / "repo"
    for rel, text in {"AGENTS.md": "# root agents\n", "CLAUDE.md": "# root claude\n", "sub/AGENTS.md": "# sub\n",
                      "evals/tasks/.keep": "",
                      "evals/repo-eval.yaml": yaml.safe_dump({
                          "schema": "repo_manifest.v1", "id": "toy", "eval_dir": "evals",
                          "guidance": {"globs": ["**/AGENTS.md"]}, "tasks": "evals/tasks",
                          "entry_points": {"grade": "python3 evals/grade.py {run_dir}"}})}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _profile(tmp_path: Path) -> Path:
    """A harness profile file, parsed but never run: these tests mock the probe that would run it."""
    path = tmp_path / "fake.yaml"
    path.write_text(yaml.safe_dump({
        "schema": "harness_profile.v1", "name": "fake", "bin": sys.executable,
        "version_cmd": ["{bin}", "--version"], "invoke": ["{bin}", "-p", "{prompt}", "--model", "{model}", "{tools}"],
        "tools": {"none": ["--tools", ""], "read": ["--tools", "Read"]}, "config_dir_env": "FAKE_CONFIG_DIR",
        "env_allow": ["PATH"], "trace": "claude-stream-json", "guidance": {"names": ["CLAUDE.md"]}}), encoding="utf-8")
    return path


def _cli(monkeypatch, capsys, *argv: str, stderr: list[str] | None = None) -> tuple[int, dict[str, Any]]:
    """Run the CLI; return its exit code and the one cli_output.v1 document it printed on stdout."""
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    code = 0
    try:
        cli.main()
    except SystemExit as exc:  # a message exits 1, as the shell sees it
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    captured = capsys.readouterr()
    if stderr is not None:
        stderr.append(captured.err)
    return code, json.loads(captured.out)


def _args(tmp_path: Path, *extra: str, probe: bool = True) -> list[str]:
    """The arguments over the fixture repository and the fake harness profile; a probe names its model, --from does
    not (--from refuses the probe's flags)."""
    root = _repo(tmp_path)
    model = ["--model", "m"] if probe else []
    return [*REACH, str(root), "--manifest", "evals/repo-eval.yaml", "--harness", str(_profile(tmp_path)),
            *model, *extra]


def _probe_payload(*, errors: int = 0, reps: bool = False) -> dict[str, Any]:
    """A guidance_reach payload as run_reach returns it: two scenario rows (one with reps), summed cost."""
    rows = [{"id": "root", "error": "harness exited 1" if errors else None, "cost_usd": 0.02},
            {"id": "cwd=.", "error": None, "cost_usd": 0.02}]
    if reps:
        rows[0]["reps"] = [{"id": "root", "cost_usd": 0.01}, {"id": "root", "cost_usd": 0.01}]
    return {"scenarios": rows, "summary": {"cost_usd": 0.04, "by_class": {}, "matrix": {}}, "files": []}


@pytest.fixture
def reach_run(monkeypatch):
    """run_reach, save_reach and the matrix are fixed: the payload the run returns, the saved path; no harness starts."""
    import dokimi.repos.reach as reach

    state: dict[str, Any] = {"payload": _probe_payload(), "raise": None, "calls": 0, "preflight": [],
                             "save_reach": reach.save_reach}

    def fake_run(*, on_preflight_cost=None, **_kwargs):
        state["calls"] += 1
        for cost in state["preflight"]:  # the sign-in preflight call, as checked_version reports it
            on_preflight_cost(cost)
        if state["raise"] is not None:
            raise state["raise"]
        return state["payload"]

    monkeypatch.setattr(reach, "run_reach", fake_run)
    monkeypatch.setattr(reach, "save_reach", lambda payload, out_dir: Path(out_dir) / "reach.json")
    monkeypatch.setattr(reach, "format_matrix", lambda payload: "MATRIX")
    return state


def test_reach_dry_run_json_is_the_plan_and_starts_no_run(monkeypatch, capsys, tmp_path, reach_run):
    reach_run["payload"] = {"files": ["AGENTS.md"], "runs": [{"scenario": "root", "argv": ["claude", "-p"]}]}
    code, doc = _cli(monkeypatch, capsys, *_args(tmp_path, "--dry-run", "--json"))

    assert code == 0 and doc["kind"] == "repo reach" and doc["status"] == "complete"
    assert doc["reason"].startswith("dry run: no model was called")
    assert doc["data"]["runs"][0]["scenario"] == "root"
    assert doc["cost"]["calls"] == 0 and doc["cost"]["cap_usd"] is None


def test_reach_run_json_is_the_payload_under_data_and_the_matrix_stays_off_stdout(monkeypatch, capsys, tmp_path,
                                                                                    reach_run):
    code, doc = _cli(monkeypatch, capsys, *_args(tmp_path, "--out-dir", str(tmp_path / "o"), "--json"))

    assert code == 0 and doc["status"] == "complete" and doc["error"] is None and doc["reason"] is None
    assert doc["data"]["schema_version"] == "guidance_reach.v1"
    assert doc["data"]["findings"] == []
    assert doc["artifacts"] == {"out": str(tmp_path / "o" / "reach.json")}
    assert doc["next"] == []
    assert reach_run["calls"] == 1


def test_reach_run_json_cost_counts_every_rep_of_a_scenario(monkeypatch, capsys, tmp_path, reach_run):
    reach_run["payload"] = _probe_payload(reps=True)
    code, doc = _cli(monkeypatch, capsys, *_args(tmp_path, "--out-dir", str(tmp_path / "o"), "--json"))

    assert code == 0
    assert doc["cost"]["spent_usd"] == pytest.approx(0.04) and doc["cost"]["calls"] == 3
    assert doc["cost"]["priced"] is True


@pytest.mark.parametrize("preflight, spent, priced", [(0.005, 0.045, True), (None, 0.04, False)])
def test_reach_run_json_cost_counts_the_sign_in_preflight_call(monkeypatch, capsys, tmp_path, reach_run, preflight,
                                                               spent, priced):
    reach_run["preflight"] = [preflight]
    code, doc = _cli(monkeypatch, capsys, *_args(tmp_path, "--out-dir", str(tmp_path / "o"), "--json"))

    assert code == 0 and doc["cost"]["calls"] == 3 and doc["cost"]["priced"] is priced
    assert doc["cost"]["spent_usd"] == pytest.approx(spent)


def test_run_reach_hands_the_preflight_cost_callback_to_the_sign_in_check(monkeypatch, tmp_path):
    import dokimi.repos.reach as reach
    from dokimi.repos import WorkTree, load_manifest
    from dokimi.repos.harness_profile import load_profile

    seen: list = []

    class Stop(Exception):
        pass

    def fake_checked_version(*_args, on_preflight_cost=None, **_kwargs):
        seen.append(on_preflight_cost)
        raise Stop

    monkeypatch.setattr(reach, "checked_version", fake_checked_version)
    tree = WorkTree(_repo(tmp_path))
    (tmp_path / "work").mkdir()
    with pytest.raises(Stop):
        reach.run_reach(tree=tree, manifest=load_manifest(tree, "evals/repo-eval.yaml"), model="m",
                        profile=load_profile(_profile(tmp_path)), out_dir=tmp_path / "out",
                        work_dir=tmp_path / "work", salt="s", on_preflight_cost=print)
    assert seen == [print]


def test_reach_run_json_one_unpriced_rep_makes_the_cost_unpriced(monkeypatch, capsys, tmp_path, reach_run):
    from dokimi.repos.reach_reps import merged_row

    reps = [{"id": "root", "error": None, "cost_usd": 0.01}, {"id": "root", "error": "exit 3", "cost_usd": None}]
    summary = {"cost_usd": 0.01, "by_class": {}, "matrix": {}}
    reach_run["payload"] = {"scenarios": [merged_row(reps)], "summary": summary, "files": []}
    code, doc = _cli(monkeypatch, capsys, *_args(tmp_path, "--out-dir", str(tmp_path / "o"), "--json"))

    assert code == 0 and doc["data"]["scenarios"][0]["cost_usd"] == 0.01
    assert doc["cost"]["calls"] == 2 and doc["cost"]["priced"] is False
    assert doc["cost"]["spent_usd"] == pytest.approx(0.01)


def test_reach_a_scenario_error_json_exits_1_with_the_payload(monkeypatch, capsys, tmp_path, reach_run):
    reach_run["payload"] = _probe_payload(errors=1)
    code, doc = _cli(monkeypatch, capsys, *_args(tmp_path, "--out-dir", str(tmp_path / "o"), "--json"))

    assert code == 1 and doc["status"] == "failed"
    assert doc["reason"] == "1 scenario(s) errored"
    assert len(doc["data"]["scenarios"]) == 2


def test_reach_a_failed_run_json_exits_1_and_says_so(monkeypatch, capsys, tmp_path, reach_run):
    from dokimi.repos.reach import ReachError

    reach_run["raise"] = ReachError("the work dir vanished")
    code, doc = _cli(monkeypatch, capsys, *_args(tmp_path, "--out-dir", str(tmp_path / "o"), "--json"))

    assert code == 1 and doc["status"] == "failed" and doc["data"] is None
    assert doc["error"] is None and doc["reason"] == "exit 1: see stderr"


@pytest.mark.parametrize("refusal", [True, False])
def test_failed_reach_reports_paid_preflight(monkeypatch, capsys, tmp_path, reach_run, refusal):
    from dokimi.repos.reach import ReachError
    from dokimi.repos.sign_in import NotSignedIn

    reach_run["preflight"] = [0.01]
    reach_run["raise"] = (NotSignedIn if refusal else ReachError)("probe cannot proceed")
    code, doc = _cli(monkeypatch, capsys, *_args(tmp_path, "--json"))

    assert code == (2 if refusal else 1)
    assert doc["status"] == "failed"
    assert doc["cost"]["calls"] == 1 and doc["cost"]["spent_usd"] == 0.01
    if refusal:
        assert doc["error"]["code"] == "input"
        assert doc["next"][0]["argv"] == ["dokimi", "repo", "reach", "--help"]


def test_reach_counted_preflight_stays_in_the_unpriced_subtotal(monkeypatch, capsys, tmp_path, reach_run):
    reach_run["preflight"] = [0.01]
    reach_run["payload"]["summary"]["cost_usd"] = None
    for row in reach_run["payload"]["scenarios"]:
        row["cost_usd"] = None
    code, doc = _cli(monkeypatch, capsys, *_args(tmp_path, "--json"))

    assert code == 0
    assert doc["cost"]["calls"] == 3 and doc["cost"]["spent_usd"] == 0.01
    assert doc["cost"]["priced"] is False


def test_reach_an_input_error_json_names_its_help_step(monkeypatch, capsys, tmp_path, reach_run):
    code, doc = _cli(monkeypatch, capsys, *_args(tmp_path, "--scenarios", "root,cw", "--json"))

    assert code == 2 and doc["status"] == "failed" and doc["error"]["code"] == "input"
    assert "unknown --scenarios kind(s) cw" in doc["error"]["message"]
    assert [s["argv"] for s in doc["next"]] == [["dokimi", "repo", "reach", "--help"]]
    assert doc["next"][0]["spends"] is False and doc["next"][0]["est_usd"] == 0
    assert reach_run["calls"] == 0


def test_reach_from_a_saved_probe_json_is_the_saved_payload_and_costs_nothing(monkeypatch, capsys, tmp_path,
                                                                              reach_run):
    import dokimi.repos.reach as reach
    import dokimi.repos.receipt as receipt

    saved = {**_probe_payload(), "schema_version": "guidance_reach.v1", "generated_at": "2026-12-01T00:00:00Z"}
    monkeypatch.setattr(reach, "load_reach", lambda path: saved)
    monkeypatch.setattr(reach, "saved_gaps", lambda payload, fmt: [])
    monkeypatch.setattr(reach, "saved_matrix_problem", lambda payload: None)
    monkeypatch.setattr(receipt, "check_saved_reach", lambda *a, **k: None)
    code, doc = _cli(monkeypatch, capsys, *_args(tmp_path, "--from", str(tmp_path / "reach.json"), "--json", probe=False))

    assert code == 0 and doc["status"] == "complete" and doc["kind"] == "repo reach"
    assert doc["data"]["scenarios"][0]["id"] == "root"
    assert doc["cost"]["calls"] == 0 and doc["cost"]["spent_usd"] == 0.0
    assert doc["artifacts"] is None and reach_run["calls"] == 0


def test_reach_from_a_saved_probe_json_keeps_the_probe_run_s_provenance(monkeypatch, capsys, tmp_path, reach_run):
    import dokimi.repos.reach as reach
    import dokimi.repos.receipt as receipt

    made_by = {"run_id": "probe-run-1", "dokimi_version": "0.0.1-old", "dokimi_commit": "deadbeef"}
    saved = {"schema_version": "guidance_reach.v1", **made_by, **_probe_payload()}
    monkeypatch.setattr(reach, "load_reach", lambda path: saved)
    monkeypatch.setattr(reach, "saved_gaps", lambda payload, fmt: [])
    monkeypatch.setattr(reach, "saved_matrix_problem", lambda payload: None)
    monkeypatch.setattr(receipt, "check_saved_reach", lambda *a, **k: None)
    monkeypatch.setenv("DOKIMI_RUN_ID", "reader-run-2")
    code, doc = _cli(monkeypatch, capsys, *_args(tmp_path, "--from", str(tmp_path / "reach.json"), "--json", probe=False))

    assert code == 0 and doc["run_id"] == "reader-run-2"
    assert {k: doc["data"][k] for k in made_by} == made_by


def test_reach_from_a_saved_probe_with_an_errored_scenario_json_exits_1(monkeypatch, capsys, tmp_path, reach_run):
    import dokimi.repos.reach as reach
    import dokimi.repos.receipt as receipt

    saved = {**_probe_payload(errors=1), "schema_version": "guidance_reach.v1"}
    monkeypatch.setattr(reach, "load_reach", lambda path: saved)
    monkeypatch.setattr(reach, "saved_gaps", lambda payload, fmt: [])
    monkeypatch.setattr(reach, "saved_matrix_problem", lambda payload: None)
    monkeypatch.setattr(receipt, "check_saved_reach", lambda *a, **k: None)
    code, doc = _cli(monkeypatch, capsys, *_args(tmp_path, "--from", str(tmp_path / "reach.json"), "--json", probe=False))

    assert code == 1 and doc["status"] == "failed" and doc["reason"] == "1 scenario(s) errored"


def _stub_receipt_write(monkeypatch) -> None:
    """Stand in for the receipt writer when these tests only need the output path."""
    import dokimi.commands.repo_reach as repo_reach

    monkeypatch.setattr(repo_reach, "_print_receipt", lambda *args, **kwargs: None)


@pytest.fixture
def saved_probe_payload():
    fixture = Path(__file__).parent / "fixtures/artifacts/guidance_reach.v1.json"
    return json.loads(fixture.read_text(encoding="utf-8"))


@pytest.mark.parametrize("filename, exit_code", [("reach.json", 5), ("effective_instructions.json", 1)])
def test_reach_json_write_failure_preserves_probe_and_cost(monkeypatch, capsys, tmp_path, reach_run,
                                                          saved_probe_payload, filename, exit_code):
    from dokimi.repos import reach

    monkeypatch.setattr(reach, "save_reach", reach_run["save_reach"])
    reach_run["payload"] = saved_probe_payload
    reach_run["preflight"] = [0.01]
    out = tmp_path / "o"
    (out / filename).mkdir(parents=True)
    code, doc = _cli(monkeypatch, capsys,
                     *_args(tmp_path, "--out-dir", str(out), "--format", "receipt", "--json"))

    assert code == exit_code
    assert doc["status"] == "failed" and filename in doc["reason"]
    assert doc["data"]["scenarios"] == saved_probe_payload["scenarios"]
    assert doc["cost"]["calls"] == len(saved_probe_payload["scenarios"]) + 1
    assert doc["cost"]["spent_usd"] == pytest.approx(saved_probe_payload["summary"]["cost_usd"] + 0.01)
    assert doc["artifacts"] == ({"out": str(out / "reach.json")} if exit_code == 1 else None)
    if exit_code == 5:
        assert doc["error"]["code"] == "infra"


def test_reach_json_saved_receipt_write_failure_preserves_archived_probe(monkeypatch, capsys, tmp_path,
                                                                       reach_run, saved_probe_payload):
    from dokimi.artifacts import save_artifact
    from dokimi.repos import receipt

    monkeypatch.setattr(receipt, "check_receipt_provenance", lambda *_args: None)
    path = tmp_path / "o" / "reach.json"
    path.with_name("effective_instructions.json").mkdir(parents=True)
    saved = save_artifact("guidance_reach", saved_probe_payload, path)
    code, doc = _cli(monkeypatch, capsys, *_args(tmp_path, "--from", str(path), "--format", "receipt",
                                                 "--json", probe=False))

    assert code == 1
    assert doc["status"] == "failed" and "effective_instructions.json" in doc["reason"]
    assert doc["data"] == saved
    assert doc["cost"]["calls"] == 0 and doc["artifacts"] is None


@pytest.mark.parametrize("saved", [True, False])
def test_reach_json_receipt_is_written_without_printing_its_body(monkeypatch, capsys, tmp_path, reach_run,
                                                                 saved_probe_payload, saved):
    from dokimi.artifacts import save_artifact
    from dokimi.repos import receipt

    path = tmp_path / "o" / "reach.json"
    if saved:
        monkeypatch.setattr(receipt, "check_receipt_provenance", lambda *_args: None)
        save_artifact("guidance_reach", saved_probe_payload, path)
        flags = ["--from", str(path)]
    else:
        reach_run["payload"] = saved_probe_payload
        path.parent.mkdir()
        flags = ["--out-dir", str(path.parent)]
    stderr: list[str] = []
    code, doc = _cli(monkeypatch, capsys,
                     *_args(tmp_path, "--format", "receipt", "--json", *flags, probe=not saved),
                     stderr=stderr)

    assert code == 0
    receipt = path.with_name("effective_instructions.json")
    assert json.loads(receipt.read_text(encoding="utf-8"))["schema_version"] == "effective_instructions.v1"
    assert doc["artifacts"]["receipt"] == str(receipt)
    assert '"schema_version": "effective_instructions.v1"' not in stderr[0]


def test_reach_receipt_json_keeps_the_receipt_off_stdout_and_names_its_file(monkeypatch, capsys, tmp_path, reach_run):
    _stub_receipt_write(monkeypatch)
    out = tmp_path / "o"
    code, doc = _cli(monkeypatch, capsys, *_args(tmp_path, "--out-dir", str(out), "--format", "receipt", "--json"))

    assert code == 0 and doc["data"]["schema_version"] == "guidance_reach.v1"
    assert doc["artifacts"] == {"out": str(out / "reach.json"), "receipt": str(out / "effective_instructions.json")}


def test_reach_from_a_saved_probe_with_a_receipt_json_names_the_receipt_beside_it(monkeypatch, capsys, tmp_path,
                                                                                  reach_run):
    import dokimi.repos.reach as reach
    import dokimi.repos.receipt as receipt

    saved = {**_probe_payload(), "schema_version": "guidance_reach.v1"}
    monkeypatch.setattr(reach, "load_reach", lambda path: saved)
    monkeypatch.setattr(reach, "saved_gaps", lambda payload, fmt: [])
    monkeypatch.setattr(receipt, "check_saved_reach", lambda *a, **k: None)
    monkeypatch.setattr(receipt, "check_receipt_provenance", lambda *a, **k: None)
    monkeypatch.setattr(receipt, "check_saved_guidance", lambda *a, **k: None)
    _stub_receipt_write(monkeypatch)
    saved_file = tmp_path / "saved" / "reach.json"
    code, doc = _cli(monkeypatch, capsys, *_args(tmp_path, "--from", str(saved_file), "--format", "receipt", "--json",
                                                 probe=False))

    assert code == 0 and doc["status"] == "complete" and doc["data"]["scenarios"][0]["id"] == "root"
    assert doc["artifacts"] == {"receipt": str(saved_file.parent / "effective_instructions.json")}
    assert reach_run["calls"] == 0


@pytest.mark.parametrize("stop, json_flag, exit_code", [("trace", True, 5), ("reach", True, 1), ("trace", False, 5)])
def test_reach_stopped_after_paid_calls_reports_each_call_made(monkeypatch, capsys, tmp_path, stop, json_flag,
                                                               exit_code):
    """The real run_reach, its harness calls faked at 0.001 each: the second scenario's call is made, then its trace
    write fails (OSError), or that call raises (ReachError). --json counts the preflight and every call that returned;
    plain output prints no document."""
    import dokimi.repos.reach as reach

    def fake_version(*_args, on_preflight_cost=None, **_kwargs):
        if on_preflight_cost is not None:
            on_preflight_cost(0.001)
        return "1.0"

    made: list[str] = []

    def fake_run_one(profile, scenario, *_args):
        made.append(scenario.id)
        if len(made) == 2 and stop == "reach":
            raise reach.ReachError("the harness stopped")
        if len(made) == 2:  # the trace write of this call meets a directory
            (out / "traces" / f"01-{re.sub(r'[^A-Za-z0-9._-]+', '_', scenario.id)}.stdout").mkdir(parents=True)
        return None, {"id": scenario.id, "error": None, "cost_usd": 0.001, "_stdout": ""}

    monkeypatch.setattr(reach, "checked_version", fake_version)
    monkeypatch.setattr(reach, "_run_one", fake_run_one)
    out = tmp_path / "o"
    argv = _args(tmp_path, "--out-dir", str(out), "--work-dir", str(tmp_path / "w"), *(["--json"] if json_flag else []))
    (tmp_path / "w").mkdir()
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    printed = capsys.readouterr().out

    assert exc.value.code == exit_code and len(made) == 2
    if not json_flag:
        assert not printed.lstrip().startswith("{")
        return
    doc = json.loads(printed)
    assert doc["status"] == "failed" and doc["data"] is None
    calls = 3 if stop == "trace" else 2
    assert doc["cost"]["calls"] == calls and doc["cost"]["spent_usd"] == pytest.approx(calls * 0.001)
    assert (doc["error"] or {}).get("code") == ("infra" if stop == "trace" else None)
