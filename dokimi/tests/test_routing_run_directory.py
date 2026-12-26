# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`skill routing`, `catalog routing` and `skill sensitivity --out-dir DIR` write a run directory (#94 R2,
R-16; docs/run-directories.md, `skill routing`, `catalog routing` and `skill sensitivity`)."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import pytest

from dokimi import cli, llm
from dokimi.artifacts import load_artifact
from dokimi.files import InputError
from dokimi.metrics.usage import UsageRecord
from dokimi.runner.plan import completeness
from dokimi.runs.resolve import resolve

QUERIES = ["profile a binary with perf", "record a perf profile of the hot loop", "parallelize my loops"]
#: Each leaf's argv, its artifact's kind and its default output without --out.
LEAVES = {
    "skill routing": (["skill", "routing", "catalog/perf", "--competitors", "catalog/tbb", "--queries", "q.json",
                       "--model", "selector-m"], "routing"),
    "catalog routing": (["catalog", "routing", "catalog", "--queries-by-skill", "by_skill.json",
                         "--model", "selector-m"], "routing"),
    "skill sensitivity": (["skill", "sensitivity", "catalog/perf", "--competitors", "catalog/tbb",
                           "--queries", "q.json", "--model", "selector-m"], "skill_sensitivity"),
}


def _skill(root: Path, name: str, description: str) -> None:
    (root / name).mkdir(parents=True)
    (root / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n\n# B\n",
                                          encoding="utf-8")


def _answer(monkeypatch, cost: float = 0.001) -> list[str]:
    """Every selector call picks card 1 at ``cost``; returns the call log."""
    calls: list[str] = []

    def pick(prompt, *_a, **_k):
        calls.append(prompt)
        return '{"pick": 1}', UsageRecord(cost_usd=cost)

    monkeypatch.setattr(llm, "llm_call_with_usage", pick)
    return calls


@pytest.fixture
def work(tmp_path, monkeypatch) -> Path:
    """cwd ``tmp_path`` (the runs root its ``results/``): a catalog of two skills, the queries of each leaf, and
    every selector call answered offline."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    monkeypatch.delenv("DOKIMI_RUN_ID", raising=False)
    _skill(tmp_path / "catalog", "perf", "Profile a binary with perf record. Use it for hot loops.")
    _skill(tmp_path / "catalog", "tbb", "Parallelize loops with task groups.")
    (tmp_path / "q.json").write_text(json.dumps(QUERIES), encoding="utf-8")
    (tmp_path / "by_skill.json").write_text(json.dumps({"perf": QUERIES[:2], "tbb": QUERIES[2:] + ["split a range"]}),
                                            encoding="utf-8")
    _answer(monkeypatch)
    return tmp_path


def _cli(monkeypatch, *argv: str) -> int:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    try:
        cli.main()
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1
    return 0


def _leaf(monkeypatch, leaf: str, *extra: str) -> int:
    return _cli(monkeypatch, *LEAVES[leaf][0], *extra)


def _ended(run_dir: Path) -> tuple[dict, dict, dict]:
    return (load_artifact("run", run_dir / "run.json"), load_artifact("plan", run_dir / "plan.v1.json"),
            load_artifact("result", run_dir / "result.v1.json"))


def _own(run: dict) -> list[dict]:
    return [a for a in run["artifacts"] if a["kind"] not in ("plan", "result")]


def _files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


def _saved(work: Path, leaf: str) -> dict:
    kind = LEAVES[leaf][1]
    return json.loads((work / "out" / f"{kind}.v1.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_out_dir_holds_run_json_the_plan_the_result_and_the_leafs_artifact(work, monkeypatch, leaf):
    """docs/run-directories.md: the result is routing.v1.json (skill_sensitivity.v1.json) in DIR, listed in run.json;
    the cell has no verdict of its own and no default output is written."""
    before = _files(work)
    assert _leaf(monkeypatch, leaf, "--out-dir", "out") == 0
    kind = LEAVES[leaf][1]
    run, plan, result = _ended(work / "out")
    assert run["status"] == "complete" and run["stop"] is None
    assert _own(run) == [{"kind": kind, "path": f"{kind}.v1.json"}]
    assert load_artifact(kind, work / "out" / f"{kind}.v1.json")["run_id"] == run["run_id"]
    assert completeness(plan, result).state == "complete"
    (cell,) = result["cells"]
    assert cell["status"] == "inconclusive" and cell["detail"].endswith("report only, no verdict")
    assert cell["model"] == "anthropic/selector-m" == plan["cells"][0]["model"]
    assert plan["cells"][0]["task"] == ("catalog" if leaf == "catalog routing" else "perf")
    assert plan["harnesses"] == [leaf]
    assert _files(work) - before == {f"out/{f}" for f in ("run.json", "plan.v1.json", "result.v1.json",
                                                          f"{kind}.v1.json")}


def test_the_cells_detail_carries_the_rates_and_a_lexical_run_has_no_model(work, monkeypatch):
    assert _cli(monkeypatch, "skill", "routing", "catalog/perf", "--competitors", "catalog/tbb", "--queries", "q.json",
                "--out-dir", "out") == 0
    _, plan, result = _ended(work / "out")
    assert plan["cells"][0]["model"] is None and plan["models"] == [None]
    assert result["cells"][0]["detail"].startswith("lexical recall@1 ")
    assert "model selection rate" not in result["cells"][0]["detail"]


def test_the_plan_pins_the_field_and_the_queries_by_their_content(work, monkeypatch):
    """A changed query or competitor changes the plan's subjects; the same inputs give the same plan."""
    def subjects(out: str) -> dict:
        assert _leaf(monkeypatch, "skill routing", "--out-dir", out) == 0
        return {s["id"]: s["fingerprint"] for s in load_artifact("plan", work / out / "plan.v1.json")["subjects"]}

    first, again = subjects("a"), subjects("b")
    (work / "q.json").write_text(json.dumps(QUERIES[:2]), encoding="utf-8")
    changed = subjects("c")
    assert first == again and set(first) == {"SKILL", "--competitors", "--queries"}
    assert changed["--queries"] != first["--queries"] and changed["SKILL"] == first["SKILL"]


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_without_out_dir_the_leaf_writes_where_it_wrote_and_makes_no_run_directory(work, monkeypatch, leaf):
    assert _leaf(monkeypatch, leaf, "--out", "copy.json") == 0
    assert load_artifact(LEAVES[leaf][1], work / "copy.json")
    assert not (work / "results").exists()
    assert not list(work.rglob("run.json"))


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_out_with_out_dir_gets_a_copy_written_after_the_run_ended(work, monkeypatch, leaf):
    assert _leaf(monkeypatch, leaf, "--out-dir", "out", "--out", "copy.json") == 0
    kind = LEAVES[leaf][1]
    copy, saved = load_artifact(kind, work / "copy.json"), load_artifact(kind, work / "out" / f"{kind}.v1.json")
    assert {k: v for k, v in copy.items() if k != "generated_at"} == {k: v for k, v in saved.items()
                                                                        if k != "generated_at"}
    assert _own(_ended(work / "out")[0]) == [{"kind": kind, "path": f"{kind}.v1.json"}]


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_a_spend_cap_ends_the_run_incomplete_with_the_partial_result_and_exits_3(work, monkeypatch, leaf):
    """docs/run-directories.md, How a run ends: the --max-usd cap is "incomplete" with stop.reason spend_cap, the
    cell not_run; the partial result is the run's file, and no --out copy is written."""
    calls = _answer(monkeypatch, cost=0.6)
    assert _leaf(monkeypatch, leaf, "--out-dir", "out", "--out", "copy.json", "--max-usd", "1") == 3
    run, plan, result = _ended(work / "out")
    assert (run["status"], run["stop"]["reason"]) == ("incomplete", "spend_cap")
    assert [c["status"] for c in result["cells"]] == ["not_run"]
    assert completeness(plan, result).state == "incomplete"
    assert _saved(work, leaf)["status"] == "partial" and _saved(work, leaf)["partial"]["calls_done"] == len(calls) == 2
    assert _own(run) == [{"kind": LEAVES[leaf][1], "path": f"{LEAVES[leaf][1]}.v1.json"}]
    assert not (work / "copy.json").exists()


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_a_spend_cap_keeps_the_json_document_of_the_stop(work, monkeypatch, capsys, leaf):
    _answer(monkeypatch, cost=0.6)
    assert _leaf(monkeypatch, leaf, "--out-dir", "out", "--max-usd", "1", "--json") == 3
    document = json.loads(capsys.readouterr().out)
    assert document["status"] == "budget_stopped"
    assert document["artifacts"]["out"] == str(Path("out") / f"{LEAVES[leaf][1]}.v1.json")


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_a_ctrl_c_leaves_run_json_incomplete_and_the_cell_not_run(work, monkeypatch, leaf):
    """docs/run-directories.md, How a run ends: on Ctrl-C "run.json says incomplete" with the cell not_run."""
    def interrupt(*_a, **_k):
        raise KeyboardInterrupt

    monkeypatch.setattr(llm, "llm_call_with_usage", interrupt)
    with pytest.raises(KeyboardInterrupt):
        _leaf(monkeypatch, leaf, "--out-dir", "out")
    run, plan, result = _ended(work / "out")
    assert (run["status"], run["stop"]["reason"]) == ("incomplete", "interrupted")
    assert [c["status"] for c in result["cells"]] == ["not_run"]


@pytest.mark.parametrize(("leaf", "ended"), [("skill routing", "incomplete"), ("catalog routing", "incomplete"),
                                             ("skill sensitivity", "failed")])
def test_failed_model_calls_are_an_infra_error_and_exit_1(work, monkeypatch, leaf, ended):
    """A result failed calls left partial (failed, for sensitivity) is no finished measurement: the cell is
    infra_error; routing exits 1 by its cells, sensitivity's exit with a message ends the run failed."""
    def fail(*_a, **_k):
        raise RuntimeError("upstream said no")

    monkeypatch.setattr(llm, "llm_call_with_usage", fail)
    assert _leaf(monkeypatch, leaf, "--out-dir", "out") == 1
    run, _, result = _ended(work / "out")
    assert run["status"] == ended
    assert [c["status"] for c in result["cells"]] == ["infra_error"]
    assert _saved(work, leaf)["status"] in ("partial", "failed")


def test_a_no_queries_record_is_kept_in_a_failed_run(work, monkeypatch, capsys):
    """#687, T99: the no_queries record is written, and the run that wrote it is no finished one (exit 2)."""
    (work / "q.json").write_text(json.dumps(["the a of"]), encoding="utf-8")
    assert _leaf(monkeypatch, "skill routing", "--out-dir", "out") == 2
    assert "with status no_queries" in capsys.readouterr().err
    run, _, result = _ended(work / "out")
    assert run["status"] == "failed" and [c["status"] for c in result["cells"]] == ["not_run"]
    assert _saved(work, "skill routing")["status"] == "no_queries"
    with pytest.raises(InputError, match="is not complete \\(failed, error\\)"):
        resolve(str(work / "out"), "routing", flag="BASE")


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_a_dry_run_makes_no_run_directory(work, monkeypatch, leaf):
    assert _leaf(monkeypatch, leaf, "--out-dir", "out", "--dry-run") == 0
    assert not (work / "out").exists()


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_a_taken_out_dir_or_a_copy_in_a_run_is_refused_before_the_field_is_read(work, monkeypatch, capsys, leaf):
    """docs/run-directories.md: a directory that is not new or empty, and a --out file in a run directory, are
    refused (exit 2) before anything is read or written."""
    def no_call(*_a, **_k):
        pytest.fail("a model was called")

    monkeypatch.setattr(llm, "llm_call_with_usage", no_call)
    (work / "taken").mkdir()
    (work / "taken" / "x").write_text("x", encoding="utf-8")
    (work / "q.json").unlink()
    (work / "by_skill.json").unlink()
    assert _leaf(monkeypatch, leaf, "--out-dir", "taken") == 2
    assert "run directory taken already exists" in capsys.readouterr().err
    assert _leaf(monkeypatch, leaf, "--out-dir", "out", "--out", "out/copy.json") == 2
    assert "is in a run directory" in capsys.readouterr().err
    assert sorted(p.name for p in (work / "taken").iterdir()) == ["x"] and not (work / "out").exists()


def test_catalog_routing_takes_out_dir_in_place_of_out(work, monkeypatch, capsys):
    """catalog routing needs --out without --out-dir: the message names both."""
    assert _cli(monkeypatch, "catalog", "routing", "catalog", "--queries-by-skill", "by_skill.json") == 2
    assert "--out <file> is where the result is written (or --out-dir DIR" in capsys.readouterr().err


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_runs_list_show_export_and_rm_treat_the_directory_as_one_run(work, monkeypatch, capsysbinary, leaf):
    """docs/runs.md: `runs export RUN` bundles one run directory; runs list groups its files as one run."""
    for run_id in ("run-a", "run-b"):
        monkeypatch.setenv("DOKIMI_RUN_ID", run_id)
        assert _leaf(monkeypatch, leaf, "--out-dir", f"results/{run_id}") == 0
    monkeypatch.delenv("DOKIMI_RUN_ID")
    capsysbinary.readouterr()
    kind = LEAVES[leaf][1]
    name = f"{kind}.v1.json"

    def out(*argv: str) -> bytes:
        assert _cli(monkeypatch, "runs", *argv) == 0
        return capsysbinary.readouterr().out

    listed = json.loads(out("list", "--json"))["data"]["runs"]
    assert sorted(r["run_id"] for r in listed) == ["run-a", "run-b"]
    assert {r["run_id"]: r["kinds"] for r in listed}["run-a"] == sorted({"plan", "result", "run", kind})
    assert sorted(a["path"] for a in json.loads(out("show", "run-a", "--json"))["data"]["artifacts"]) == sorted(
        f"run-a/{f}" for f in ("plan.v1.json", "result.v1.json", "run.json", name))
    with tarfile.open(fileobj=io.BytesIO(out("export", "run-a")), mode="r:gz") as bundle:
        assert {Path(n).name for n in bundle.getnames()} == {"bundle.json", "run.json", "plan.v1.json",
                                                             "result.v1.json", name}
    out("rm", "run-a")
    assert list((work / "results" / "run-a").iterdir()) == []
    assert (work / "results" / "run-b" / "run.json").is_file()


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_a_run_resolves_to_its_result(work, monkeypatch, leaf):
    """docs/runs.md, Reading a run: a run's directory, or its run_id under the runs root, reads the artifact it lists."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-a")
    assert _leaf(monkeypatch, leaf, "--out-dir", "results/run-a") == 0
    kind = LEAVES[leaf][1]
    path = str(Path("results") / "run-a" / f"{kind}.v1.json")
    assert resolve("results/run-a", kind, flag="--from") == path == resolve("run-a", kind, flag="--from")


def test_routing_compare_reads_two_catalog_routing_runs(work, monkeypatch, capsys):
    """`catalog routing-compare BASE OTHER` takes the runs of `catalog routing --out-dir` by directory or run_id."""
    monkeypatch.setenv("DOKIMI_RUN_ID", "base")
    assert _leaf(monkeypatch, "catalog routing", "--out-dir", "results/base") == 0
    monkeypatch.setenv("DOKIMI_RUN_ID", "other")
    assert _leaf(monkeypatch, "catalog routing", "--out-dir", "results/other") == 0
    capsys.readouterr()
    assert _cli(monkeypatch, "catalog", "routing-compare", "base", "results/other") == 0
    assert "4 paired queries" in capsys.readouterr().out


def test_routing_compare_refuses_a_run_that_has_not_ended_complete(work, monkeypatch, capsys):
    _answer(monkeypatch, cost=0.6)
    assert _leaf(monkeypatch, "catalog routing", "--out-dir", "stopped", "--max-usd", "1") == 3
    capsys.readouterr()
    assert _cli(monkeypatch, "catalog", "routing-compare", "stopped", "stopped") == 2
    assert "is not complete (incomplete, spend_cap)" in capsys.readouterr().err


def test_a_permanent_provider_error_is_an_infra_error_with_the_calls_made(work, monkeypatch):
    """#677: a run-wide provider error stops the arm with a partial result; the run is no budget stop, so its cell
    is infra_error and run.json says incomplete by its cell, with no stop reason."""
    class AuthenticationError(Exception):
        """Named as a provider's: novelty.routing_stop.is_run_wide reads the class name."""

    def no_credentials(*_a, **_k):
        raise AuthenticationError("Unable to locate credentials")

    monkeypatch.setattr(llm, "llm_call_with_usage", no_credentials)
    assert _leaf(monkeypatch, "skill routing", "--out-dir", "out") == 1
    run, _, result = _ended(work / "out")
    assert (run["status"], run["stop"]) == ("incomplete", None)
    (cell,) = result["cells"]
    assert cell["status"] == "infra_error" and cell["detail"].endswith("0 of 3 model calls made")


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_a_max_usd_a_cli_login_cannot_enforce_is_refused_before_the_run_directory(work, monkeypatch, capsys, leaf):
    """datagen_rundir: "a dry run or a refusal makes no directory", so a retry with --max-calls can take DIR."""
    assert _leaf(monkeypatch, leaf, "--model", "claude-cli/sonnet", "--max-usd", "1", "--out-dir", "out") == 2
    assert "Cap the run with --max-calls N" in capsys.readouterr().err
    assert not (work / "out").exists()


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_failed_calls_and_a_cap_stop_are_an_infra_error_as_the_exit_1_says(work, monkeypatch, leaf):
    """docs/run-directories.md: failed calls make the cell infra_error and exit 1 even when the cap stopped the
    run too; run.json is incomplete by its cell, not a spend_cap stop."""
    replies = iter([RuntimeError("upstream said no")])

    def reply(*_a, **_k):
        if isinstance(error := next(replies, None), Exception):
            raise error
        return '{"pick": 1}', UsageRecord(cost_usd=0.6)

    monkeypatch.setattr(llm, "llm_call_with_usage", reply)
    reps = ["--reps", "2"] if leaf == "skill routing" else []  # more calls than the cap lets run
    assert _leaf(monkeypatch, leaf, "--out-dir", "out", "--max-usd", "1", *reps) == 1
    run, _, result = _ended(work / "out")
    assert (run["status"], run["stop"]) == ("incomplete", None)
    (cell,) = result["cells"]
    assert cell["status"] == "infra_error" and "1 of 3 model call(s) failed" in cell["detail"]
    assert _saved(work, leaf)["partial"]["reason"] == "spend_cap"


def test_one_lost_sensitivity_call_is_an_infra_error_as_the_exit_1_says(work, monkeypatch):
    """Sensitivity saves a result with a failed call as partial and exits 1 (#2235): the cell is infra_error with
    the lost calls, not a finished inconclusive measurement, and run.json is incomplete by its cell."""
    replies = iter([RuntimeError("upstream said no")])

    def reply(*_a, **_k):
        if isinstance(error := next(replies, None), Exception):
            raise error
        return '{"pick": 1}', UsageRecord(cost_usd=0.001)

    monkeypatch.setattr(llm, "llm_call_with_usage", reply)
    assert _leaf(monkeypatch, "skill sensitivity", "--out-dir", "out") == 1
    run, _, result = _ended(work / "out")
    assert (run["status"], run["stop"]) == ("incomplete", None)
    (cell,) = result["cells"]
    assert cell["status"] == "infra_error" and cell["detail"] == "1 of 9 model call(s) failed"
    assert _saved(work, "skill sensitivity")["status"] == "partial"


@pytest.mark.parametrize("flag", [("--seed", "7"), ("--reps", "2"), ("--max-output-tokens", "64")])
def test_the_plans_grader_pins_the_seed_the_reps_and_the_output_ceiling(work, monkeypatch, flag):
    """docs/run-directories.md: the grader is pinned by --seed, --reps and --max-output-tokens."""
    def grader(out: str, *extra: str) -> str:
        assert _leaf(monkeypatch, "skill routing", "--out-dir", out, *extra) == 0
        return load_artifact("plan", work / out / "plan.v1.json")["grader"]["digest"]

    assert grader("a") == grader("b") != grader("c", *flag)


def test_catalog_routings_plan_pins_the_acceptable_picks(work, monkeypatch):
    """--queries-by-skill is pinned with the acceptable picks it lists, not only its requests."""
    def fingerprint(out: str) -> str:
        assert _leaf(monkeypatch, "catalog routing", "--out-dir", out) == 0
        subjects = load_artifact("plan", work / out / "plan.v1.json")["subjects"]
        return next(s["fingerprint"] for s in subjects if s["id"] == "--queries-by-skill")

    plain = fingerprint("a")
    (work / "by_skill.json").write_text(json.dumps({
        "perf": [QUERIES[0], {"query": QUERIES[1], "acceptable": ["tbb"]}],
        "tbb": QUERIES[2:] + ["split a range"]}), encoding="utf-8")
    assert fingerprint("b") != plain


@pytest.mark.parametrize(("leaf", "detail"), [("skill routing", "lexical recall@1 "),
                                              ("skill sensitivity", "baseline selection rate "),
                                              ("catalog routing", "2 skills in the field, 2 with queries")])
def test_a_finished_cells_detail_says_what_it_measured(work, monkeypatch, leaf, detail):
    """docs/run-directories.md: the detail of a finished cell, by leaf."""
    assert _leaf(monkeypatch, leaf, "--out-dir", "out") == 0
    assert _ended(work / "out")[2]["cells"][0]["detail"].startswith(detail)
