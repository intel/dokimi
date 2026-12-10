# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A second-judge call that raised makes `skill novelty probe` and `analyze` exit 1 after the result is written (#1774).

docs/quickstart.md, exit codes: exit 1 is "a model call that failed and the run went on". The run stays counted
in `judge2.n_errored` and out of the agreement figures; a reply that names no verdict is not a failed call.
"""

from __future__ import annotations

import json

import pytest

from dokimi import llm
from dokimi.novelty.judge2 import regrade
from dokimi.novelty.client import LLMClient
from dokimi.novelty.measure import MeasureResult, Probe, ProbeRun
from tests.test_failed_call_exit import Unforeseen, _analyze_argv, _probe_argv, _respond, _run

BROKEN = Unforeseen("the second judge broke")
RIGHT = "correct_complete"


def _judge2_responding(raises: Exception | None = None, reply: str | None = None):
    """The ``j2`` model raises ``raises`` or answers ``reply``; every other model gets its usual reply."""
    usual = _respond(nth=10_000)

    def respond(request):
        if request.model == "j2":
            if raises is not None:
                raise raises
            return reply
        return usual(request)

    return respond


def _measured() -> MeasureResult:
    probe = Probe(atom_id="a0", kind="direct", question="q0", expected="e")
    run = ProbeRun(atom_id="a0", probe_kind="direct", arm="full", question="q0", response="r", verdict=RIGHT)
    return MeasureResult(runs=[run], arms=("no_artifact", "full"), probes=[probe])


def _raising(error: Exception) -> LLMClient:
    def transport(prompt, system):
        raise error

    return LLMClient(model="j2", transport=transport)


def test_regrade_keeps_the_second_judge_call_that_raised_and_its_record_as_it_was():
    failed: list[str] = []
    out = regrade(_measured(), _raising(RuntimeError("boom")), failed=failed)
    assert (out["n_sampled"], out["n_errored"], out["n_compared"]) == (1, 1, 0)
    assert failed == ["grade call: RuntimeError: boom"]
    assert "failed" not in out and "failed_calls" not in out


def test_regrade_without_a_list_still_counts_the_errored_run():
    out = regrade(_measured(), _raising(RuntimeError("boom")))
    assert (out["n_sampled"], out["n_errored"]) == (1, 1)


@pytest.mark.parametrize("reply", ["not json", '{"verdict": null}', '{"verdict": ""}'])
def test_regrade_with_a_reply_naming_no_verdict_is_no_failed_call(reply):
    failed: list[str] = []
    judge2 = LLMClient(model="j2", transport=lambda prompt, system: (reply, None))
    out = regrade(_measured(), judge2, failed=failed)
    assert out["n_errored"] == 1 and failed == []


def test_analyze_with_a_raised_second_judge_call_writes_its_artifact_and_exits_1(tmp_path, monkeypatch, capsys):
    argv = [*_analyze_argv(tmp_path), "--judge2", "j2", "--judge2-frac", "1"]
    assert _run(monkeypatch, argv, _judge2_responding(raises=BROKEN)) == 1
    artifact = json.loads((tmp_path / "out" / "novelty.json").read_text(encoding="utf-8"))
    assert artifact["judge2"]["n_errored"] == artifact["judge2"]["n_sampled"] > 0
    assert artifact["judge2"]["n_compared"] == 0
    assert "call(s) failed (last error: grade call: Unforeseen: the second judge broke)" in capsys.readouterr().err


def test_probe_with_a_raised_second_judge_call_writes_probes_json_and_exits_1(tmp_path, monkeypatch, capsys):
    argv = [*_probe_argv(tmp_path, monkeypatch), "--judge2", "j2", "--judge2-frac", "1"]
    assert _run(monkeypatch, argv, _judge2_responding(raises=BROKEN)) == 1
    saved = json.loads((tmp_path / "probes.json").read_text(encoding="utf-8"))
    assert saved["judge2"]["n_errored"] > 0 and saved["judge2"]["n_compared"] == 0
    assert "(last error: grade call: Unforeseen: the second judge broke)" in capsys.readouterr().err


@pytest.mark.parametrize("sub", ["analyze", "probe"])
def test_a_second_judge_reply_naming_no_verdict_exits_0(tmp_path, monkeypatch, sub):
    base = _analyze_argv(tmp_path) if sub == "analyze" else _probe_argv(tmp_path, monkeypatch)
    argv = [*base, "--judge2", "j2", "--judge2-frac", "1"]
    assert _run(monkeypatch, argv, _judge2_responding(reply='{"verdict": null}')) == 0


def test_the_second_judge_failures_are_added_to_the_measurement_not_replaced(tmp_path, monkeypatch, capsys):
    argv = [*_probe_argv(tmp_path, monkeypatch), "--judge2", "j2", "--judge2-frac", "1"]
    usual = _judge2_responding(raises=BROKEN)
    seen: list[str] = []

    def respond(request):
        if request.model != "j2" and "Rewrite each statement" in llm.prompt_text(request) and not seen:
            seen.append("wording")
            raise Unforeseen("wording broke")
        return usual(request)

    assert _run(monkeypatch, argv, respond) == 1
    err = capsys.readouterr().err
    assert "1 wording call(s) failed (last error: Unforeseen: wording broke)" in err
    assert "answer/grade call(s) failed (last error: grade call: Unforeseen: the second judge broke)" in err
