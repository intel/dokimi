# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`tools preference --out-dir` writes a run directory (#94 R2, R-7; docs/run-directories.md)."""

from __future__ import annotations

import json
import threading
from concurrent.futures import Future
from pathlib import Path

import pytest

import dokimi.llm as llm
from tests.cli_refusal import refusal
from tests.test_tool_preference import _Resp

from dokimi import cli
from dokimi.artifacts import load_artifact
from dokimi.runner.plan import completeness

GROUPS = Path(__file__).resolve().parent / "fixtures" / "tool_preference" / "groups.json"
#: --factors assertive over the fixture: two pair groups of 2 + 4 items, one control group of 2 + 2.
N_ITEMS = 16


@pytest.fixture
def cwd(tmp_path, monkeypatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    return tmp_path


def _first_twin(messages, model, tools=None, **kw):
    return _Resp([tools[0]["function"]["name"]])


def _run(monkeypatch, *argv: str) -> None:
    monkeypatch.setattr("sys.argv", ["dokimi", "tools", "preference", "--groups", str(GROUPS), "--model", "m",
                                     "--factors", "assertive", "--concurrency", "1", *argv])
    cli.main()


def _ended(run_dir: Path) -> tuple[dict, dict, dict]:
    return (load_artifact("run", run_dir / "run.json"), load_artifact("plan", run_dir / "plan.v1.json"),
            load_artifact("result", run_dir / "result.v1.json"))


def test_a_run_directory_holds_the_plan_the_result_and_the_artifact(cwd, monkeypatch):
    """docs/run-directories.md, `tools preference`: one planned cell per item and rep; a call has no verdict,
    so a scored one is inconclusive; --out is a copy only when given."""
    monkeypatch.setattr(llm, "chat_completion", _first_twin)
    _run(monkeypatch, "--reps", "2", "--out-dir", "out")

    record, plan, result = _ended(cwd / "out")
    assert (record["status"], record["stop"]) == ("complete", None)
    assert {(a["kind"], a["path"]) for a in record["artifacts"]} == {
        ("plan", "plan.v1.json"), ("result", "result.v1.json"), ("tool_preference", "tool_preference.v1.json")}
    assert plan["budget"] == {"cells": N_ITEMS * 2, "agent_calls": N_ITEMS * 2, "cost_usd": None}
    assert {c["status"] for c in result["cells"]} == {"inconclusive"}
    assert result["cells"][0]["detail"] == "first turn: A"
    assert completeness(plan, result).complete
    data = load_artifact("tool_preference", cwd / "out" / "tool_preference.v1.json")
    assert data["run_id"] == record["run_id"] and data["summary"]["n_calls"] == N_ITEMS * 2
    # each item's two reps, in the order the calls are taken
    cells = {item["id"]: (first, second) for item, first, second
             in zip(data["items"], plan["cells"][::2], plan["cells"][1::2], strict=True)}
    for item_id, arm in (("G01-baseline-Bfirst", "baseline/B-first"), ("G01-assertive-A-last", "assertive/A-last"),
                         ("G02-assertive-B-first", "assertive/B-first"), ("N01-assertive-B-first", "assertive/B-first")):
        first, second = cells[item_id]
        assert (first["task"], first["arm"], first["rep"]) == (item_id[:3], arm, 1)
        assert (second["arm"], second["rep"]) == (arm, 2)
    assert not (cwd / "tool_preference.json").exists()


def test_out_with_out_dir_gets_a_copy_of_the_runs_artifact(cwd, monkeypatch, capsys):
    """docs/run-directories.md, `tools preference`: "With `--out-dir`, `--out FILE` gets a copy of the artifact"."""
    monkeypatch.setattr(llm, "chat_completion", _first_twin)
    _run(monkeypatch, "--reps", "1", "--out-dir", "out", "--out", "copy.json")

    assert f"-> {Path('out') / 'tool_preference.v1.json'} (copy: copy.json)" in capsys.readouterr().out
    assert json.loads((cwd / "copy.json").read_text(encoding="utf-8")) == \
        json.loads((cwd / "out" / "tool_preference.v1.json").read_text(encoding="utf-8"))


def test_without_out_dir_no_run_directory_is_made(cwd, monkeypatch):
    """docs/run-directories.md, `tools preference`: "without `--out-dir` it writes `tool_preference.json`
    (or `--out FILE`) as before"."""
    monkeypatch.setattr(llm, "chat_completion", _first_twin)
    _run(monkeypatch, "--reps", "1")

    assert sorted(p.name for p in cwd.iterdir()) == ["tool_preference.json"]
    assert "run_id" in json.loads((cwd / "tool_preference.json").read_text(encoding="utf-8"))


def test_a_dry_run_makes_no_run_directory(cwd, monkeypatch):
    """docs/run-directories.md, `tools preference`: "`--dry-run` makes no directory"."""
    monkeypatch.setattr(llm, "chat_completion", lambda *a, **k: pytest.fail("called the model"))
    _run(monkeypatch, "--dry-run", "--out-dir", "out")

    assert not (cwd / "out").exists()


@pytest.mark.parametrize(("reason", "price", "max_usd", "ran"), [("spend_cap", 0.01, "0.02", 2),
                                                                  ("no_price", None, "5", 1)])
def test_a_budget_stop_leaves_run_json_incomplete_and_a_result(cwd, monkeypatch, reason, price, max_usd, ran):
    """docs/run-directories.md: "hits its --max-usd cap, or a call with no price | incomplete | spend_cap,
    no_price | the cells left are not_run"; the partial tool_preference.v1 stays, and the exit is 3."""
    monkeypatch.setattr(llm, "chat_completion", _first_twin)
    monkeypatch.setattr(llm, "_safe_completion_cost", lambda *a, **k: price)
    with refusal() as out:
        _run(monkeypatch, "--reps", "1", "--max-usd", max_usd, "--out-dir", "out")

    assert out.code == 3
    record, plan, result = _ended(cwd / "out")
    assert (record["status"], record["stop"]["reason"]) == ("incomplete", reason)
    statuses = [c["status"] for c in result["cells"]]
    assert statuses == ["inconclusive"] * ran + ["not_run"] * (N_ITEMS - ran)
    assert result["cells"][-1]["detail"] == f"the run stopped before this cell ({reason})"
    assert plan["budget"]["cost_usd"] == float(max_usd)
    data = load_artifact("tool_preference", cwd / "out" / "tool_preference.v1.json")
    assert data["summary"]["n_skipped"] == N_ITEMS - ran
    assert f"See {Path('out') / 'tool_preference.v1.json'}" in out.err


def test_a_failed_call_is_an_infra_error_and_all_failed_exits_1(cwd, monkeypatch):
    """docs/run-directories.md, `tools preference`: "a failed call is `infra_error` with its error"; "When every
    call fails the command exits 1 and the run is `incomplete` by its cells"."""
    def refused(*a, **k):
        raise RuntimeError("model refused")

    monkeypatch.setattr(llm, "chat_completion", refused)
    with refusal() as out:
        _run(monkeypatch, "--reps", "1", "--out-dir", "out")

    assert out.code == 1
    record, _, result = _ended(cwd / "out")
    assert (record["status"], record["stop"]) == ("incomplete", None)
    assert {(c["status"], c["detail"]) for c in result["cells"]} == {("infra_error", "RuntimeError: model refused")}


def test_a_rejected_artifact_ends_the_run_failed(cwd, monkeypatch):
    """docs/run-directories.md: "raises any other error, or exits with another code | failed | error"; a
    tool_preference.v1 the schema rejects leaves no artifact, so the run is not complete by its cells."""
    import dokimi.artifacts as artifacts

    real = artifacts.save_artifact

    def reject_the_artifact(kind, data, path, **kw):
        if kind == "tool_preference":
            raise artifacts.ArtifactValidationError("results: not an array")
        return real(kind, data, path, **kw)

    monkeypatch.setattr(llm, "chat_completion", _first_twin)
    monkeypatch.setattr(artifacts, "save_artifact", reject_the_artifact)
    with refusal() as out:
        _run(monkeypatch, "--reps", "1", "--out-dir", "out")

    assert out.code == 1 and "Error: tool_preference artifact rejected: results: not an array" in out.err
    record = load_artifact("run", cwd / "out" / "run.json")
    assert (record["status"], record["stop"]["reason"]) == ("failed", "error")
    assert "ArtifactValidationError" in record["stop"]["detail"]


def test_ctrl_c_keeps_the_calls_that_ended_without_waiting_for_one_in_flight(cwd, monkeypatch, capsys):
    """docs/run-directories.md: "gets Ctrl-C | incomplete | interrupted | the cells left are not_run"; `tools
    preference`: "the run is recorded without waiting for the calls in flight: result.v1.json and
    tool_preference.v1.json keep the calls that ended before the stop ... A call in flight ... is left out of both"."""
    calls, release = [], threading.Event()

    def stop_at_the_third(messages, model, tools=None, **kw):
        calls.append(1)
        if len(calls) == 3:
            raise KeyboardInterrupt
        if len(calls) > 3:
            release.wait(timeout=5)  # in flight while the stop unwinds: the record must not wait for it
        return _Resp([tools[0]["function"]["name"]])

    monkeypatch.setattr(llm, "chat_completion", stop_at_the_third)
    monkeypatch.setattr(llm, "_safe_completion_cost", lambda *a, **k: 0.01)
    try:
        with pytest.raises(KeyboardInterrupt):
            _run(monkeypatch, "--reps", "1", "--out-dir", "out")
    finally:
        release.set()

    record, _, result = _ended(cwd / "out")
    assert (record["status"], record["stop"]["reason"]) == ("incomplete", "interrupted")
    assert ("tool_preference", "tool_preference.v1.json") in {(a["kind"], a["path"]) for a in record["artifacts"]}
    statuses = [c["status"] for c in result["cells"]]
    assert statuses[:2] == ["inconclusive"] * 2 and set(statuses[2:]) == {"not_run"}
    data = load_artifact("tool_preference", cwd / "out" / "tool_preference.v1.json")
    assert [r["skipped"] for r in data["results"]] == [False] * 2 + [True] * (N_ITEMS - 2)
    assert data["summary"]["n_skipped"] == N_ITEMS - 2
    assert (data["usage"]["n_calls"], data["usage"]["cost_usd"]) == (2, 0.02)
    assert "The run was stopped: 14 of 16 call(s) not run" in capsys.readouterr().err
    assert len(calls) <= 4


def test_a_call_that_ends_after_a_stop_is_left_out_of_what_the_stop_keeps():
    """tool_preference.run_probe: "a call that ends after the stop is left out, of them and of on_result";
    docs/run-directories.md: "A call in flight at the stop is left out of both"."""
    from dokimi import tool_preference as tp

    items = tp.build_items(tp.load_groups(json.loads(GROUPS.read_text(encoding="utf-8"))), ["assertive"])[:2]
    second_started, release, worker = threading.Event(), threading.Event(), []

    def call(item):
        if item is items[0]:
            second_started.wait(timeout=5)  # the second call is in flight when this one stops the run
            raise KeyboardInterrupt
        worker.append(threading.current_thread())
        second_started.set()
        release.wait(timeout=5)
        return {"called": [], "usage": {"cost_usd": 0.01}}

    reported, progress, kept = [], [], []
    try:
        with pytest.raises(KeyboardInterrupt):
            tp.run_probe(items, call, concurrency=2, on_progress=lambda *a: progress.append(a),
                         on_result=reported.append, on_stop=kept.extend)
    finally:
        release.set()
    worker[0].join(timeout=5)

    assert not worker[0].is_alive()
    assert (reported, progress) == ([], [])
    assert [(r["item_id"], r["skipped"]) for r in kept] == [(i["id"], True) for i in items]


@pytest.mark.parametrize("flag", ["--out", "--items-out"])
@pytest.mark.parametrize("where", ["this run", "another run"])
def test_a_file_in_a_run_directory_is_refused_before_any_call(cwd, monkeypatch, flag, where):
    """docs/run-directories.md, `tools preference`: a --out or --items-out file in this run's directory or
    in one holding a run.json is refused (exit 2) before any call: it could replace that run's files."""
    monkeypatch.setattr(llm, "chat_completion", lambda *a, **k: pytest.fail("called the model"))
    (cwd / "old").mkdir()
    (cwd / "old" / "run.json").write_text("{}", encoding="utf-8")
    target = "out/run.json" if where == "this run" else "old/sub/../run.json"
    with refusal() as out:
        _run(monkeypatch, "--reps", "1", "--out-dir", "out", flag, target)

    assert out.code == 2 and f"{flag} {target} is in a run directory" in out.err
    assert not (cwd / "out").exists()
    assert (cwd / "old" / "run.json").read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize("flag", ["--out", "--items-out"])
def test_a_file_that_would_hold_the_run_directory_is_refused_before_any_call(cwd, monkeypatch, flag):
    """docs/run-directories.md, `tools preference`: a --out or --items-out that is the run directory's parent
    is refused (exit 2) before any call: the run makes it a directory, so the file could not be written."""
    monkeypatch.setattr(llm, "chat_completion", lambda *a, **k: pytest.fail("called the model"))
    with refusal() as out:
        _run(monkeypatch, "--reps", "1", "--out-dir", "output/run", flag, "./output")

    assert out.code == 2 and f"{flag} ./output holds the run directory output/run" in out.err
    assert list(cwd.iterdir()) == []


def test_a_taken_out_dir_is_refused_before_anything_is_written(cwd, monkeypatch):
    """docs/run-directories.md, `tools preference`: "An `--out-dir` that exists and is not an empty directory
    ... (is) refused (exit 2) before anything is written"."""
    monkeypatch.setattr(llm, "chat_completion", lambda *a, **k: pytest.fail("called the model"))
    (cwd / "out").mkdir()
    (cwd / "out" / "x").write_text("x", encoding="utf-8")
    with refusal() as out:
        _run(monkeypatch, "--reps", "1", "--out-dir", "out", "--items-out", "items.json", "--out", "a/b/copy.json")

    assert out.code == 2 and "run directory out already exists" in out.err
    assert sorted(p.name for p in cwd.iterdir()) == ["out"]


def test_the_plans_suite_hash_covers_the_system_prompt_and_cues_sent():
    """plan.v1: a suite's hash is the digest of its content; the system prompt and the cues a document
    overrides are sent with the items, so two runs with another of either do not share a plan digest."""
    from dokimi import tool_preference as tp

    doc = tp.load_groups(json.loads(GROUPS.read_text(encoding="utf-8")))
    cued = {**doc, "cues": {"assertive": "Use this one."}}
    prompted = {**doc, "system": "Answer directly unless a tool is needed."}
    hashes = [tp.plan(tp.build_items(d, ["assertive"]), model="m", reps=1, max_cost_usd=None)["suites"][0]["hash"]
              for d in (doc, doc, cued, prompted)]
    assert hashes[0] == hashes[1]
    assert len({hashes[0], hashes[2], hashes[3]}) == 3


class _PoolWhoseWorkerTookTheNextJob:
    """A pool in which a worker had taken the next job when the stop came: its shutdown runs that job."""

    def __init__(self, max_workers: int) -> None:
        self.left: list = []
        self.raised = False

    def submit(self, fn, index):
        future = Future()
        if self.raised:  # queued: the stop comes before a worker is free
            self.left.append((fn, index))
            return future
        try:
            future.set_result(fn(index))
        except BaseException as exc:  # noqa: BLE001 - kept on the future, as a real pool does
            self.raised = True
            future.set_exception(exc)
        return future

    def shutdown(self, wait: bool = True, cancel_futures: bool = False) -> None:
        if cancel_futures and self.left:
            fn, index = self.left.pop(0)
            fn(index)


def test_a_job_taken_after_the_stop_is_not_called(monkeypatch):
    """tool_preference.run_probe: a stop goes on at once, "no queued call starts"; docs/run-directories.md:
    "On Ctrl-C or a signal no queued call starts"."""
    from dokimi import tool_preference as tp

    items = tp.build_items(tp.load_groups(json.loads(GROUPS.read_text(encoding="utf-8"))), ["assertive"])[:3]
    called = []

    def call(item):
        called.append(item["id"])
        if len(called) == 1:
            raise KeyboardInterrupt
        return {"called": []}

    monkeypatch.setattr(tp, "ThreadPoolExecutor", _PoolWhoseWorkerTookTheNextJob)
    kept = []
    with pytest.raises(KeyboardInterrupt):
        tp.run_probe(items, call, concurrency=2, on_stop=kept.extend)

    assert called == [items[0]["id"]]
    assert [r["skipped"] for r in kept] == [True] * 3


def test_a_stop_in_a_worker_is_not_held_behind_a_slower_call():
    """tool_preference.run_probe: a stop goes on at once, "no queued call starts, and the calls in flight are
    not waited for" -- also when the stop comes from a later call while an earlier one is still running."""
    from dokimi import tool_preference as tp

    items = tp.build_items(tp.load_groups(json.loads(GROUPS.read_text(encoding="utf-8"))), ["assertive"])[:5]
    release = threading.Event()
    called, ended = [], []

    def call(item):
        called.append(item["id"])
        if item is items[0]:
            release.wait(10)
            ended.append(item["id"])
        elif item is items[1]:
            raise KeyboardInterrupt
        return {"called": []}

    kept = []
    try:
        with pytest.raises(KeyboardInterrupt):
            tp.run_probe(items, call, concurrency=2, on_stop=kept.extend)
        stopped_while_blocked = not ended
    finally:
        release.set()

    assert stopped_while_blocked
    assert sorted(called) == sorted([items[0]["id"], items[1]["id"]])
    assert [r["skipped"] for r in kept] == [True] * 5


class _PoolWhoseWorkerGoesOn:
    """A pool whose one worker, after a call raised, takes the next jobs before the main thread sees the stop."""

    def __init__(self, max_workers: int) -> None:
        pass

    def submit(self, fn, index):
        future = Future()
        try:
            future.set_result(fn(index))
        except BaseException as exc:  # noqa: BLE001 - kept on the future, as a real pool does
            future.set_exception(exc)
        return future

    def shutdown(self, wait: bool = True, cancel_futures: bool = False) -> None:
        pass


def test_the_worker_that_raised_the_stop_starts_no_queued_call(monkeypatch):
    """tool_preference.run_probe: a stop "goes on at once: no queued call starts" -- also for the jobs the
    worker that raised it takes before the main thread wakes."""
    from dokimi import tool_preference as tp

    items = tp.build_items(tp.load_groups(json.loads(GROUPS.read_text(encoding="utf-8"))), ["assertive"])[:4]
    called = []

    def call(item):
        called.append(item["id"])
        if item is items[1]:
            raise KeyboardInterrupt
        return {"called": []}

    monkeypatch.setattr(tp, "ThreadPoolExecutor", _PoolWhoseWorkerGoesOn)
    kept = []
    with pytest.raises(KeyboardInterrupt):
        tp.run_probe(items, call, concurrency=2, on_stop=kept.extend)

    assert called == [items[0]["id"], items[1]["id"]]
    assert [r["skipped"] for r in kept] == [False, True, True, True]
