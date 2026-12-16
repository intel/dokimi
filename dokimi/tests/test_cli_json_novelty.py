# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``content novelty analyze --json`` (#94 F2): the dry-run estimate, a stopped run, a finished run and an input
error's ``next``. The dry run and the unit documents make no model call; the stop is raised by the fake run.

Part of #94.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from dokimi import cli
from dokimi.commands import novelty as novelty_cmd
from dokimi.commands.novelty_routing_report import PartialStop
from dokimi.files import InputError
from dokimi.novelty.client import SpendCapReached


def _cli(monkeypatch, capsys, *argv: str) -> tuple[int, dict[str, Any]]:
    """Run the CLI; return its exit code and the one cli_output.v1 document it printed on stdout."""
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    code = 0
    try:
        cli.main()
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)


def _skill(tmp_path) -> str:
    body = "\n\n".join(f"Section {i}. Do not enable the legacy driver number {i} on a production host."
                       for i in range(20))
    (tmp_path / "SKILL.md").write_text(f"---\nname: s\ndescription: d\n---\n\n# S\n\n{body}\n", encoding="utf-8")
    return f"skill:{tmp_path}"


def _doc(capsys, state: dict, stop: SystemExit | None, *, max_usd: float | None = 0.05) -> dict[str, Any]:
    args = argparse.Namespace(artifact="skill:x", max_usd=max_usd, json=True)
    novelty_cmd._emit_analyze(args, state, stop)
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("kind", ["skill", "text"])
def test_analyze_dry_run_json_is_a_complete_estimate_and_writes_nothing(tmp_path, monkeypatch, capsys, kind):
    monkeypatch.chdir(tmp_path)
    if kind == "skill":
        artifact = _skill(tmp_path)
    else:
        runbook = tmp_path / "runbook.md"
        runbook.write_text("# Runbook\n\nPin the driver version before deployment.\n", encoding="utf-8")
        artifact = f"text:{runbook}"
    code, doc = _cli(monkeypatch, capsys, "content", "novelty", "analyze", "--artifact", artifact,
                     "--dry-run", "--json")

    assert code == 0 and doc["status"] == "complete" and doc["error"] is None
    assert doc["kind"] == "content novelty analyze"
    assert doc["data"]["dry_run"] is True and "expected_usd" in doc["data"]["estimate"]
    assert doc["cost"]["calls"] == 0 and doc["cost"]["spent_usd"] == 0.0
    assert not list(tmp_path.rglob("novelty.json"))


def test_retired_skill_analyze_prints_the_new_route_and_flag_in_one_step(monkeypatch, capsys):
    code, doc = _cli(monkeypatch, capsys, "skill", "novelty", "analyze", "--artifact",
                     "text:my runbook.md", "--estimate-only", "--json")

    assert code == 2 and doc["error"]["code"] == "moved"
    assert doc["error"]["message"] == (
        "moved: dokimi content novelty analyze --artifact 'text:my runbook.md' --dry-run --json"
    )


def test_analyze_input_error_json_names_its_help_as_the_next_step(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    code, doc = _cli(monkeypatch, capsys, "content", "novelty", "analyze", "--artifact",
                     f"skill:{tmp_path / 'missing'}", "--json")

    assert code == 2 and doc["status"] == "failed" and doc["error"]["code"] == "input"
    assert len(doc["next"]) == 1
    step = doc["next"][0]
    assert step["argv"][-1] == "--help" and step["argv"][:-1] == ["dokimi", "content", "novelty", "analyze"]
    assert step["spends"] is False and step["est_usd"] == 0


def test_a_run_the_cap_stopped_is_budget_stopped_and_keeps_its_cost(tmp_path, capsys):
    state = {"payload": {"cost": {"usd": 0.02, "llm_calls": 3}, "status": "partial"}, "partial": True,
             "out": tmp_path / "novelty.json"}
    doc = _doc(capsys, state, PartialStop("the measurement stopped at the cap", 3))

    assert doc["status"] == "budget_stopped" and doc["reason"] == "the measurement stopped at the cap"
    assert doc["limits"] == [{"code": "max_usd", "text": "the measurement stopped at the cap"}]
    assert doc["cost"]["spent_usd"] == 0.02 and doc["cost"]["calls"] == 3 and doc["cost"]["cap_usd"] == 0.05
    assert doc["artifacts"] is None  # the partial record is a sidecar: no novelty.json path is claimed
    assert doc["data"] == state["payload"]


def test_a_finished_run_with_a_failed_call_is_partial_and_names_the_saved_file(tmp_path, capsys):
    out = tmp_path / "novelty.json"
    state = {"payload": {"cost": {"usd": 0.01, "llm_calls": 2}}, "partial": False, "out": out}
    doc = _doc(capsys, state, PartialStop("1 call failed; the result is saved, so this exits 1", 1))

    assert doc["status"] == "partial" and doc["limits"] == []
    assert doc["artifacts"] == {"out": str(out)}
    assert doc["cost"]["spent_usd"] == 0.01


def test_a_finished_run_is_complete_and_names_the_saved_file(tmp_path, capsys):
    out = tmp_path / "novelty.json"
    state = {"payload": {"cost": {"usd": 0.01, "llm_calls": 2}}, "partial": False, "out": out}
    doc = _doc(capsys, state, None)

    assert doc["status"] == "complete" and doc["verdict"] is None and doc["error"] is None
    assert doc["artifacts"] == {"out": str(out)}
    assert doc["subjects"] == [{"subject": "skill:x", "verdict": None}]


def test_a_spend_cap_raised_inside_the_run_exits_as_stops_at_cap_does_and_documents_it(monkeypatch, capsys, tmp_path):
    def capped(_args, _state):
        raise SpendCapReached("the spend cap was reached")

    monkeypatch.setattr(novelty_cmd, "_novelty_analyze", capped)
    args = argparse.Namespace(artifact="skill:x", max_usd=0.01, json=True)

    with pytest.raises(SystemExit) as exc:
        novelty_cmd.cmd_novelty_analyze(args)

    assert "nothing was written" in str(exc.value.code)
    doc = json.loads(capsys.readouterr().out)
    assert doc["status"] == "failed" and "nothing was written" in doc["reason"]  # nothing was saved to keep


# --- the other paid leaves of this slice: eval questions analyze, skill sensitivity --------------------------

QUESTIONS = ["What is oneTBB?", "How to use parallel_for?", "Explain task_arena internals"]


@pytest.fixture
def no_client(monkeypatch):
    """A dry run and a refused cap make no model call and build no client."""
    from dokimi import llm
    from dokimi.novelty import client as client_mod

    def refuse(*_a, **_k):
        raise AssertionError("a model client was built or called")

    monkeypatch.setattr(llm.LLM, "__init__", refuse)
    monkeypatch.setattr(client_mod.LLMClient, "__init__", refuse)
    return refuse


@pytest.fixture
def priced(monkeypatch):
    """List price 0.01 per call, so the estimate is a known figure."""
    from dokimi import llm_pricing

    monkeypatch.setattr(llm_pricing, "list_cost_usd", lambda *_a: 0.01)


def test_questions_analyze_dry_run_json_is_the_estimate_and_writes_nothing(tmp_path, monkeypatch, capsys,
                                                                          no_client, priced):
    questions = tmp_path / "questions.json"
    questions.write_text(json.dumps({"questions": QUESTIONS}), encoding="utf-8")
    out = tmp_path / "quality.json"
    code, doc = _cli(monkeypatch, capsys, "eval", "questions", "analyze", "--questions", str(questions),
                     "--product", "oneTBB", "--out", str(out), "--dry-run", "--json")

    assert code == 0 and doc["status"] == "complete" and doc["kind"] == "eval questions analyze"
    assert doc["data"]["dry_run"] is True and doc["data"]["estimate"]["calls"] == len(QUESTIONS)
    assert doc["cost"]["calls"] == 0 and not out.exists()


def test_questions_analyze_refused_cap_json_is_budget_stopped_and_exits_3(tmp_path, monkeypatch, capsys,
                                                                          no_client, priced):
    questions = tmp_path / "questions.json"
    questions.write_text(json.dumps({"questions": QUESTIONS}), encoding="utf-8")
    code, doc = _cli(monkeypatch, capsys, "eval", "questions", "analyze", "--questions", str(questions),
                     "--product", "oneTBB", "--model", "codex-cli/openai/gpt-4o", "--max-usd", "5", "--json")

    assert code == 3 and doc["status"] == "budget_stopped"
    assert doc["limits"][0]["code"] == "max_usd" and "CLI login" in doc["limits"][0]["text"]
    assert doc["cost"]["calls"] == 0 and doc["cost"]["spent_usd"] == 0.0


def test_skill_sensitivity_dry_run_json_is_the_estimate_and_sends_nothing(tmp_path, monkeypatch, capsys,
                                                                        no_client, priced):
    def skill(name, description):
        path = tmp_path / name
        path.mkdir()
        (path / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n",
                                       encoding="utf-8")
        return str(path)

    artifact = skill("gold", "Tunes parallel loops. Pins threads to cores.")
    rival = skill("rival", "Formats dates for reports.")
    queries = tmp_path / "queries.json"
    queries.write_text(json.dumps(["speed up my loop", "format a date"]), encoding="utf-8")
    code, doc = _cli(monkeypatch, capsys, "skill", "sensitivity", artifact, "--competitors", rival,
                     "--queries", str(queries), "--model", "selector-m", "--reps", "1", "--dry-run", "--json")

    assert code == 0 and doc["status"] == "complete" and doc["kind"] == "skill sensitivity"
    assert doc["data"]["dry_run"] is True and doc["data"]["estimate"]["estimate_only"] is True
    assert doc["cost"]["calls"] == 0


# --- stop_document: the reason of an int-coded exit, and a stop that kept no result ----------------------------


def test_an_int_coded_stop_has_a_reason_that_says_it_stopped_not_its_bare_code():
    from dokimi.cli_output import stop_document

    doc = stop_document("eval questions review", {"reviews_saved": True}, SystemExit(3))

    assert doc["status"] == "budget_stopped" and doc["reason"] == "the run stopped (exit 3)"
    assert doc["limits"] == [{"code": "max_usd", "text": "the run stopped (exit 3)"}]


def test_a_call_cap_stop_names_the_call_limit_not_the_usd_cap():
    from dokimi.cli_output import limit_code_of, stop_document

    data = {"partial": {"reason": "call_cap", "message": "the --max-calls cap was reached"}}
    doc = stop_document("skill routing", data, PartialStop("the --max-calls cap was reached", 3),
                        limit_code=limit_code_of(data))

    assert doc["status"] == "budget_stopped" and doc["limits"][0]["code"] == "max_calls"
    assert limit_code_of({"partial": {"reason": "spend_cap"}}) == "max_usd"


def test_a_stop_that_kept_no_result_is_failed_and_takes_the_reason_given():
    from dokimi.cli_output import stop_document

    doc = stop_document("eval questions review", None, SystemExit(1), reason="no complete review was saved")

    assert doc["status"] == "failed" and doc["data"] is None and doc["reason"] == "no complete review was saved"


def test_questions_analyze_cap_reached_mid_run_json_is_a_failed_document_with_its_cost(tmp_path, monkeypatch,
                                                                                    capsys, no_client):
    from dokimi import spend_preview
    from dokimi.questions.quality_analyzer import QuestionQualityAnalyzer
    from dokimi.spend import SpendCapReached as CapReached

    questions = tmp_path / "questions.json"
    questions.write_text(json.dumps({"questions": QUESTIONS}), encoding="utf-8")
    monkeypatch.setattr(spend_preview, "gate", lambda *_a, **_k: None)  # the gate passes: the run starts

    def capped(self, *_a, **_k):
        self.spend.calls += 2  # the calls made before the cap: their cost is what the document keeps
        self.spend.spent_usd += 0.02
        raise CapReached("the spend cap was reached")

    monkeypatch.setattr(QuestionQualityAnalyzer, "analyze", capped)
    code, doc = _cli(monkeypatch, capsys, "eval", "questions", "analyze", "--questions", str(questions),
                     "--product", "oneTBB", "--max-usd", "0.05", "--json")

    assert code == 1 and doc["status"] == "failed" and doc["data"] is None
    assert doc["cost"]["calls"] == 2 and doc["cost"]["spent_usd"] == 0.02
    assert "the --max-usd cap was reached" in doc["reason"] and "no report was written" in doc["reason"]
    assert doc["cost"]["cap_usd"] == 0.05 and doc["artifacts"] is None


def test_a_stop_before_the_payload_reports_the_calls_its_clients_made(tmp_path, capsys):
    """A cap reached in a stage that returns no partial result still reports what the run paid: the clients'
    spend, not zero (the cost of the stop is read from the clients the run built)."""
    from dokimi.spend import Spend

    class FakeClient:
        def spend(self):
            return Spend(calls=2, spent_usd=0.02)

        def cost_summary(self):
            return {"role": "answerer", "usd": 0.02, "llm_calls": 2}

    state = {"clients": [FakeClient()]}
    doc = _doc(capsys, state, SystemExit("the spend cap was reached; nothing was written"))

    assert doc["status"] == "failed" and doc["cost"]["calls"] == 2 and doc["cost"]["spent_usd"] == 0.02
    assert doc["cost"]["remaining_usd"] == 0.03 and doc["artifacts"] is None


def test_questions_analyze_exit_2_after_its_calls_is_an_input_document_that_names_its_help(tmp_path, monkeypatch,
                                                                                          capsys, no_client):
    from dokimi import spend_preview
    from dokimi.questions.quality_analyzer import QuestionQualityAnalyzer

    questions = tmp_path / "questions.json"
    questions.write_text(json.dumps({"questions": QUESTIONS}), encoding="utf-8")
    monkeypatch.setattr(spend_preview, "gate", lambda *_a, **_k: None)

    def unwritable(self, *_a, **_k):
        raise SystemExit(2)  # what exit_on_unwritable does after the calls

    monkeypatch.setattr(QuestionQualityAnalyzer, "analyze", unwritable)
    code, doc = _cli(monkeypatch, capsys, "eval", "questions", "analyze", "--questions", str(questions),
                     "--product", "oneTBB", "--json")

    assert code == 2 and doc["status"] == "failed" and doc["error"]["code"] == "input"
    assert len(doc["next"]) == 1 and doc["next"][0]["argv"][-1] == "--help"


def test_catalog_routing_status_follows_the_exit_the_stop_took():
    import contextlib
    import io

    from dokimi.commands.novelty_routing import _emit_saved

    def doc_of(stop, reason):
        payload = {"n_candidates": 2, "partial": {"reason": reason, "message": "m"}}
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            _emit_saved("catalog routing", argparse.Namespace(max_usd=None), (payload, Path("r.json"), None),
                        stop, subjects=None)
        return json.loads(buf.getvalue())

    # a cap reached with a failed call too: the run exits 1 (failed call), so the document is partial
    failed = doc_of(PartialStop("1 of 4 model call(s) failed", 1), "spend_cap")
    assert failed["status"] == "partial" and "1 of 4 model call(s) failed" in failed["reason"]
    budget = doc_of(SystemExit(3), "no_price")
    assert budget["status"] == "budget_stopped" and budget["reason"] == "m"


class _SpentClient:
    """A client that made two priced calls: the cost a document must keep when a write fails after them."""

    def spend(self):
        from dokimi.spend import Spend

        return Spend(calls=2, spent_usd=0.02)

    def cost_summary(self):
        return {"role": "selector", "usd": 0.02, "llm_calls": 2}


@pytest.mark.parametrize("error, exit_code", [(OSError, 5), (InputError, 2)])
def test_a_write_failing_after_the_paid_calls_keeps_their_cost_in_the_document(
        monkeypatch, capsys, tmp_path, error, exit_code):
    (tmp_path / "x.json").write_text("{}")  # an earlier run's novelty.json: this run did not write it

    def wrote_nothing(_args, state):
        state.update(payload={"cost": {"usd": 0.02, "llm_calls": 2}}, partial=False, out=tmp_path / "x.json")
        state["clients"] = [_SpentClient()]
        raise error("read-only file system")

    monkeypatch.setattr(novelty_cmd, "_novelty_analyze", wrote_nothing)
    code, doc = _cli(monkeypatch, capsys, "content", "novelty", "analyze", "--artifact", "skill:x",
                     "--max-usd", "0.05", "--json")

    assert code == exit_code and doc["status"] == "failed" and "then it failed" in doc["reason"]
    assert doc["cost"]["calls"] == 2 and doc["cost"]["spent_usd"] == 0.02
    assert doc["artifacts"] is None  # not the earlier run's file
    if exit_code == 2:
        assert doc["error"]["code"] == "input" and doc["error"]["retryable"] is False
        [step] = doc["next"]
        assert step["argv"] == ["dokimi", "content", "novelty", "analyze", "--help"]
        assert step["why"] == "Show the arguments and inputs this command accepts."
    else:
        assert doc["error"]["code"] == "infra" and doc["error"]["retryable"] is True
        assert doc["next"] == []


def test_a_finished_novelty_run_costs_the_judge2_regrade_too(tmp_path, capsys):
    # payload["cost"] rolls up the pipeline's roles only; the --judge2 regrade's calls live in the clients
    state = {"payload": {"cost": {"usd": 0.01, "llm_calls": 1}}, "partial": False, "out": tmp_path / "novelty.json",
             "clients": [_SpentClient()]}
    novelty_cmd._emit_analyze(argparse.Namespace(artifact="skill:x", max_usd=0.05, json=True), state, None)

    doc = json.loads(capsys.readouterr().out)
    assert doc["status"] == "complete" and doc["cost"]["calls"] == 2 and doc["cost"]["spent_usd"] == 0.02


def test_skill_sensitivity_whose_saved_result_failed_is_a_failed_document(tmp_path, capsys):
    from dokimi.commands import skill_sensitivity as sens

    payload = {"status": "failed", "cost": {"usd": 0.0, "llm_calls": 3}}
    state = {"payload": payload, "out": tmp_path / "sensitivity.json", "selector": _SpentClient()}
    sens._emit(argparse.Namespace(artifact="skill:x", max_usd=None, json=True), state,
               SystemExit("Model call failures left no shared queries for a measurement."))

    doc = json.loads(capsys.readouterr().out)
    assert doc["status"] == "failed" and doc["cost"]["calls"] == 2


def test_catalog_routing_a_write_failing_after_the_calls_keeps_their_cost(monkeypatch, capsys):
    from dokimi.commands import novelty_routing as nr

    def wrote_nothing(args):
        args.cost_clients = [_SpentClient()]
        raise OSError("read-only file system")

    monkeypatch.setattr(nr, "cmd_routing", wrote_nothing)
    args = argparse.Namespace(max_usd=None, json=True)

    with pytest.raises(OSError):
        nr.cmd_catalog_routing(args)

    doc = json.loads(capsys.readouterr().out)
    assert doc["status"] == "failed" and doc["cost"]["calls"] == 2 and doc["cost"]["spent_usd"] == 0.02


def test_a_crash_after_the_document_is_printed_leaves_one_document_and_exits_5(tmp_path, monkeypatch, capsys):
    """Through cli.main: the write failure's document is the only one on stdout (cli.py's crash handler does not
    print a second), and the exit is the crash's exit 5."""

    def wrote_nothing(_args, state):
        state.update(payload={"cost": {"usd": 0.02, "llm_calls": 2}}, partial=False, out=tmp_path / "x.json")
        state["clients"] = [_SpentClient()]
        raise OSError("read-only file system")

    monkeypatch.setattr(novelty_cmd, "_novelty_analyze", wrote_nothing)
    code, doc = _cli(monkeypatch, capsys, "content", "novelty", "analyze", "--artifact", _skill(tmp_path), "--json")

    assert code == 5 and doc["status"] == "failed" and doc["cost"]["calls"] == 2


def test_novelty_crash_before_the_payload_keeps_paid_calls(tmp_path, monkeypatch, capsys):
    import importlib

    from dokimi.metrics.usage import UsageRecord
    from dokimi.novelty import cost
    from dokimi.novelty.client import LLMClient

    def client(model, provider, role, _args):
        return LLMClient(model=model, provider=provider, role=role,
                         transport=lambda _prompt, _system: ("reply", UsageRecord(cost_usd=0.01)))

    def fail_after_calls(_text, _config, *, extractor, answerer, **_kwargs):
        extractor.text("extract")
        answerer.text("answer")
        raise OSError("analysis stopped before building its payload")

    monkeypatch.setattr(cost, "client", client)
    monkeypatch.setattr(importlib.import_module("dokimi.novelty.analyze"), "analyze", fail_after_calls)
    out = tmp_path / "novelty.json"
    out.write_text("previous run", encoding="utf-8")
    code, doc = _cli(monkeypatch, capsys, "content", "novelty", "analyze", "--artifact", _skill(tmp_path),
                     "--max-usd", "0.05", "--out", str(out), "--json")

    assert code == 5 and doc["status"] == "failed" and doc["error"]["code"] == "infra"
    assert "analysis stopped before building its payload" in doc["error"]["message"]
    assert doc["cost"]["calls"] == 2 and doc["cost"]["spent_usd"] == 0.02
    assert doc["artifacts"] is None and doc["data"] is None
    assert out.read_text(encoding="utf-8") == "previous run"


def test_analyze_command_keeps_capped_cost(tmp_path, monkeypatch, capsys):
    import importlib
    from types import SimpleNamespace

    out = tmp_path / "novelty.json"
    out.write_text("previous run", encoding="utf-8")
    result = SimpleNamespace(
        artifact={"cost": {"usd": 0.02, "llm_calls": 3}}, measure_result=None,
        partial={"reason": "spend_cap", "message": "the measurement stopped at the cap"},
    )
    from dokimi.novelty import cost
    from dokimi.novelty.client import LLMClient

    def clients(_args):
        return _SpentClient(), LLMClient(model="a", provider="openai", role="answerer"), LLMClient(
            model="j", provider="openai", role="judge")

    monkeypatch.setattr(cost, "clients", clients)
    monkeypatch.setattr(importlib.import_module("dokimi.novelty.analyze"), "analyze", lambda *a, **k: result)
    code, doc = _cli(monkeypatch, capsys, "content", "novelty", "analyze", "--artifact", _skill(tmp_path),
                     "--max-usd", "0.05", "--out", str(out), "--json")

    assert code == 3 and doc["status"] == "budget_stopped"
    assert doc["cost"]["spent_usd"] == 0.02 and doc["cost"]["calls"] == 2
    sidecar = tmp_path / "novelty.partial.json"
    assert doc["artifacts"] == {"out": str(sidecar)}
    assert json.loads(sidecar.read_text(encoding="utf-8")) == doc["data"]
    assert out.read_text(encoding="utf-8") == "previous run"


def test_analyze_command_counts_judge2_on_stop(tmp_path, monkeypatch, capsys):
    import importlib

    from dokimi.novelty import cost
    from dokimi.novelty.client import LLMClient

    def client(model, provider, role, _args):
        return LLMClient(model=model, provider=provider, role=role)

    def stopped(*_args, **_kwargs):
        raise SystemExit(1)

    monkeypatch.setattr(cost, "client", client)
    monkeypatch.setattr(novelty_cmd, "judge2_client", lambda *_args: _SpentClient())
    monkeypatch.setattr(importlib.import_module("dokimi.novelty.analyze"), "analyze", stopped)
    code, doc = _cli(monkeypatch, capsys, "content", "novelty", "analyze", "--artifact", _skill(tmp_path),
                     "--judge2", "openai/regrade", "--json")

    assert code == 1 and doc["status"] == "failed"
    assert doc["cost"]["calls"] == 2 and doc["cost"]["spent_usd"] == 0.02


def test_json_leaf_exit_2_without_a_document_includes_help(tmp_path, monkeypatch, capsys):
    def refused(*_args):
        raise SystemExit(2)

    monkeypatch.setattr(novelty_cmd, "_novelty_analyze", refused)
    code, doc = _cli(monkeypatch, capsys, "content", "novelty", "analyze", "--artifact", _skill(tmp_path), "--json")

    assert code == 2 and doc["status"] == "failed" and doc["error"]["code"] == "input"
    assert doc["next"][0]["argv"] == ["dokimi", "content", "novelty", "analyze", "--help"]


def test_analyze_keeps_known_subtotal_before_an_unpriced_call(capsys):
    from dokimi.spend import Spend

    class MixedClient:
        def spend(self):
            return Spend(calls=2, spent_usd=0.02, unpriced_calls=1)

        def cost_summary(self):
            return {"role": "answerer", "usd": None, "llm_calls": 2}

    doc = _doc(capsys, {"clients": [MixedClient()]}, SystemExit("unpriced call"))
    assert doc["cost"]["spent_usd"] == 0.02 and doc["cost"]["calls"] == 2
    assert doc["cost"]["priced"] is False and doc["cost"]["remaining_usd"] is None


@pytest.mark.parametrize("save_error", [None, OSError, RuntimeError])
def test_sensitivity_keeps_the_known_subtotal(tmp_path, monkeypatch, capsys, save_error):
    from dokimi import llm
    from dokimi.commands import skill_sensitivity
    from dokimi.metrics.usage import UsageRecord

    def skill(name, description):
        path = tmp_path / name
        path.mkdir()
        (path / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n",
                                       encoding="utf-8")
        return str(path)

    usage = iter([UsageRecord(cost_usd=0.02), None])
    monkeypatch.setattr(llm, "llm_call_with_usage", lambda *_args, **_kwargs: ('{"pick": 1}', next(usage)))
    if save_error:
        def disk_full(*_args, **_kwargs):
            raise save_error("writer stopped")
        monkeypatch.setattr(skill_sensitivity, "save_result", disk_full)
    queries = tmp_path / "queries.json"
    queries.write_text(json.dumps(["speed up my loop"]), encoding="utf-8")
    out = tmp_path / "sensitivity.json"
    code, doc = _cli(monkeypatch, capsys, "skill", "sensitivity", skill("gold", "Tunes parallel loops."),
                     "--competitors", skill("rival", "Formats dates for reports."), "--queries", str(queries),
                     "--model", "selector-m", "--out", str(out), "--json")

    assert doc["cost"]["calls"] == 2 and doc["cost"]["spent_usd"] == 0.02
    assert doc["cost"]["priced"] is False and doc["cost"]["remaining_usd"] is None
    if save_error:
        assert code == 5 and doc["error"]["code"] == "infra" and doc["artifacts"] is None
        assert doc["error"]["message"].endswith("writer stopped")
        assert not out.exists()
    else:
        assert code == 0 and doc["status"] == "complete" and doc["artifacts"] == {"out": str(out)}


@pytest.mark.parametrize("checkpoint_intact", [True, False])
def test_questions_review_write_failure_names_only_the_saved_checkpoint(
        tmp_path, monkeypatch, capsys, checkpoint_intact):
    from dokimi.questions import panel_reviewer
    from dokimi.metrics.usage import UsageRecord

    real_save = panel_reviewer.save_artifact
    saved = []

    def disk_full_on_second_save(kind, data, path):
        if saved:
            if not checkpoint_intact:
                path.write_text("{", encoding="utf-8")  # the writer can fall back to an in-place write
            raise OSError("disk full")
        saved.append(real_save(kind, data, path))

    monkeypatch.setattr(panel_reviewer, "save_artifact", disk_full_on_second_save)
    monkeypatch.setattr(panel_reviewer, "llm_call_with_usage",
                        lambda *_a, **_k: ('{"specificity": 75}', UsageRecord(cost_usd=0.02)))
    questions = tmp_path / "questions.json"
    questions.write_text(json.dumps({"questions": QUESTIONS}), encoding="utf-8")
    out = tmp_path / "panel.json"
    code, doc = _cli(monkeypatch, capsys, "eval", "questions", "review", "--questions", str(questions),
                     "--product", "oneTBB", "--reviewers", "domain_expert", "--out", str(out), "--json")

    assert code == 2 and doc["error"]["code"] == "input"
    [step] = doc["next"]
    assert step["argv"] == ["dokimi", "eval", "questions", "review", "--help"]
    assert step["why"] == "Show the arguments and inputs this command accepts."
    assert doc["cost"]["calls"] == 2 and doc["cost"]["spent_usd"] == 0.04
    if checkpoint_intact:
        assert doc["status"] == "partial" and doc["data"]["reviews_saved"] == 1
        assert doc["artifacts"] == {"out": str(out)}
        assert json.loads(out.read_text(encoding="utf-8"))["total"] == 1
    else:
        assert doc["status"] == "failed"
        assert doc["artifacts"] is None and doc["data"] is None


@pytest.mark.parametrize("leaf", ["analyze", "review"])
@pytest.mark.parametrize("all_fail", [False, True])
def test_question_reports_expose_model_failures(tmp_path, monkeypatch, capsys, leaf, all_fail):
    from dokimi.metrics.usage import UsageRecord
    from dokimi.questions import panel_reviewer, quality_analyzer

    replies = iter(["bad reply", "bad reply" if all_fail else '{"difficulty": "advanced", "specificity": 75}'])
    analyzer = quality_analyzer if leaf == "analyze" else panel_reviewer
    monkeypatch.setattr(analyzer, "llm_call_with_usage", lambda *_a, **_k: (next(replies), UsageRecord(cost_usd=0.02)))
    questions = tmp_path / "questions.json"
    questions.write_text(json.dumps({"questions": QUESTIONS[:2]}), encoding="utf-8")
    out = tmp_path / "report.json"
    extra = ["--reviewers", "domain_expert"] if leaf == "review" else []
    code, doc = _cli(monkeypatch, capsys, "eval", "questions", leaf, "--questions", str(questions),
                     "--product", "oneTBB", "--out", str(out), "--concurrency", "1", "--json", *extra)

    assert code == 1 and doc["status"] == ("failed" if all_fail else "partial")
    assert doc["data"]["failed_calls"] == (2 if all_fail else 1)
    assert doc["cost"]["calls"] == 2 and doc["cost"]["spent_usd"] == 0.04
    assert doc["artifacts"] == {"out": str(out)}


@pytest.mark.parametrize("leaf", ["analyze", "review"])
def test_question_reports_keep_cost_after_unexpected_write_failure(tmp_path, monkeypatch, capsys, leaf):
    from dokimi.metrics.usage import UsageRecord
    from dokimi.questions import panel_reviewer, quality_analyzer

    def fail(*_args, **_kwargs):
        raise RuntimeError("report writer crashed")

    analyzer = quality_analyzer if leaf == "analyze" else panel_reviewer
    target = quality_analyzer.QuestionQualityAnalyzer if leaf == "analyze" else panel_reviewer
    monkeypatch.setattr(target, "save_report" if leaf == "analyze" else "save_artifact", fail)
    monkeypatch.setattr(analyzer, "llm_call_with_usage", lambda *_a, **_k: (
        '{"difficulty": "advanced", "specificity": 75}', UsageRecord(cost_usd=0.02)))
    questions = tmp_path / "questions.json"
    questions.write_text(json.dumps({"questions": QUESTIONS[:2]}), encoding="utf-8")
    out = tmp_path / "report.json"
    extra = ["--reviewers", "domain_expert"] if leaf == "review" else []
    code, doc = _cli(monkeypatch, capsys, "eval", "questions", leaf, "--questions", str(questions),
                     "--product", "oneTBB", "--out", str(out), "--concurrency", "1", "--json", *extra)

    assert code == 5 and doc["status"] == "failed" and doc["error"]["code"] == "infra"
    assert "report writer crashed" in doc["error"]["message"]
    assert doc["cost"]["calls"] == (2 if leaf == "analyze" else 1)
    assert doc["cost"]["spent_usd"] == (0.04 if leaf == "analyze" else 0.02)
    assert doc["artifacts"] is None and not out.exists()
