# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A second judge that a stop ends makes `content novelty probe` and `analyze` exit after the result is written (#2035).

docs/quickstart.md, exit codes: exit 1 is "a stop on a permanent provider error"; exit 3 is "the run stopped short
because a budget ran out (`--max-usd`, or a call with no price) and kept the partial output" (`probe` and `analyze`).
The second judge's stop is no exception to either: the result file stays as it is written (a finished result with a
`judge2.stopped` block, not a `.partial.json`), and the exit code follows the stop's reason.
"""

from __future__ import annotations

import json
import shutil

import pytest

from dokimi import llm
from dokimi.metrics.usage import UsageRecord
from tests.failed_call_helpers import _analyze_argv, _probe_argv, _respond, _run

J2 = ["--judge2", "j2", "--judge2-frac", "1"]
RIGHT = '{"verdict": "correct_complete"}'


class AuthenticationError(Exception):
    """Named as litellm's: a permanent error every later call would meet."""


def _responding(raises: Exception | None = None, calls: list[str] | None = None, price: float | None = None,
               j2_priced: bool = True):
    """The ``j2`` model raises ``raises`` or grades right; every other model gets its usual reply.

    ``calls`` collects the models asked; ``price`` is what each call costs (None: no cost is reported);
    ``j2_priced=False`` leaves the cost out of ``j2``'s replies only."""
    usual = _respond(nth=10_000)

    def respond(request):
        if calls is not None:
            calls.append(request.model)
        if request.model == "j2":
            if raises is not None:
                raise raises
            item = RIGHT
        else:
            item = usual(request)
        if price is None or (request.model == "j2" and not j2_priced):
            return item
        usage = UsageRecord(prompt_tokens=10, completion_tokens=5, total_tokens=15, cost_usd=price,
                            model=request.model, provider=request.provider)
        return llm.Reply(text=item, usage=usage, finish_reason="stop")

    return respond


def _argv(tmp_path, monkeypatch, sub):
    base = _analyze_argv(tmp_path) if sub == "analyze" else _probe_argv(tmp_path, monkeypatch)
    return [*base, *J2]


def _clear_run(tmp_path) -> None:
    """Remove the counting run's output: analyze --out-dir opens a run directory, which a second run may not reuse."""
    shutil.rmtree(tmp_path / "out", ignore_errors=True)


def _stopped_run(tmp_path, sub, reason: str) -> None:
    """analyze --out-dir: the run a stopped second judge ends is ``incomplete`` with the stop's reason, its arms
    measured and its finished analysis listed (#1944 review)."""
    if sub != "analyze":
        return
    run = json.loads((tmp_path / "out" / "run.json").read_text(encoding="utf-8"))
    result = json.loads((tmp_path / "out" / "result.v1.json").read_text(encoding="utf-8"))
    assert (run["status"], run["stop"]["reason"]) == ("incomplete", reason)
    assert "novelty.v1.json" in {a["path"] for a in run["artifacts"]}
    assert {c["status"] for c in result["cells"]} == {"inconclusive"}


def _saved(tmp_path, sub) -> dict:
    path = tmp_path / "out" / "novelty.v1.json" if sub == "analyze" else tmp_path / "probes.json"
    assert path.is_file() and not list(path.parent.glob("*.partial*.json"))
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("sub", ["analyze", "probe"])
def test_a_second_judge_stopped_by_a_permanent_error_writes_its_result_and_exits_1(tmp_path, monkeypatch, capsys, sub):
    argv = _argv(tmp_path, monkeypatch, sub)
    assert _run(monkeypatch, argv, _responding(raises=AuthenticationError("invalid api key"))) == 1
    judge2 = _saved(tmp_path, sub)["judge2"]
    assert judge2["stopped"] == "permanent error: invalid api key"
    if sub == "analyze":  # not a budget stop: the run ends by its cells, as for a call that failed
        assert json.loads((tmp_path / "out" / "run.json").read_text(encoding="utf-8"))["stop"] is None
    err = capsys.readouterr().err
    assert "WARNING second judge stopped: permanent error: invalid api key" in err
    assert "second judge stopped: permanent error: invalid api key; the result is in" in err
    assert err.rstrip().endswith("so this exits 1")


@pytest.mark.parametrize("sub", ["analyze", "probe"])
def test_a_second_judge_stopped_by_the_spend_cap_keeps_its_result_and_exits_3(tmp_path, monkeypatch, capsys, sub):
    argv = _argv(tmp_path, monkeypatch, sub)
    calls: list[str] = []
    assert _run(monkeypatch, argv, _responding(raises=AuthenticationError("x"), calls=calls, price=1.0)) == 1
    before_judge2 = len([m for m in calls if m != "j2"])
    _clear_run(tmp_path)
    capsys.readouterr()
    # the cap equals the cost of every call before the second judge's first
    assert _run(monkeypatch, [*argv, "--max-usd", str(before_judge2)], _responding(price=1.0)) == 3
    judge2 = _saved(tmp_path, sub)["judge2"]
    assert judge2["stopped"].startswith("spend cap reached")
    _stopped_run(tmp_path, sub, "spend_cap")
    err = capsys.readouterr().err
    assert "WARNING second judge stopped: spend cap reached" in err
    assert err.rstrip().endswith("so this exits 3")


@pytest.mark.parametrize("sub", ["analyze", "probe"])
def test_a_second_judge_stopped_by_the_call_cap_exits_3(tmp_path, monkeypatch, sub):
    argv = _argv(tmp_path, monkeypatch, sub)
    calls: list[str] = []
    assert _run(monkeypatch, argv, _responding(raises=AuthenticationError("x"), calls=calls)) == 1
    before_judge2 = len([m for m in calls if m != "j2"])
    _clear_run(tmp_path)
    assert _run(monkeypatch, [*argv, "--max-calls", str(before_judge2)], _responding()) == 3
    assert _saved(tmp_path, sub)["judge2"]["stopped"].startswith("call cap reached")
    _stopped_run(tmp_path, sub, "call_cap")


@pytest.mark.parametrize("sub", ["analyze", "probe"])
@pytest.mark.parametrize("cap, code", [("--max-calls", "max_calls"), ("--max-usd", "max_usd")])
def test_json_names_the_cap_that_stopped_the_second_judge(tmp_path, monkeypatch, capsys, sub, cap, code):
    argv = _argv(tmp_path, monkeypatch, sub)
    calls: list[str] = []
    assert _run(monkeypatch, argv, _responding(raises=AuthenticationError("x"), calls=calls, price=1.0)) == 1
    before_judge2 = len([m for m in calls if m != "j2"])
    _clear_run(tmp_path)
    capsys.readouterr()
    assert _run(monkeypatch, [*argv, cap, str(before_judge2), "--json"], _responding(price=1.0)) == 3
    document = json.loads(capsys.readouterr().out)
    assert document["status"] == "budget_stopped"
    assert [limit["code"] for limit in document["limits"]] == [code]


@pytest.mark.parametrize("sub", ["analyze", "probe"])
def test_a_second_judge_stopped_by_a_call_with_no_price_exits_3(tmp_path, monkeypatch, capsys, sub):
    argv = [*_argv(tmp_path, monkeypatch, sub), "--max-usd", "100"]
    assert _run(monkeypatch, argv, _responding(price=1.0, j2_priced=False)) == 3
    assert _saved(tmp_path, sub)["judge2"]["stopped"].startswith("no price is known")
    assert capsys.readouterr().err.rstrip().endswith("so this exits 3")
    _clear_run(tmp_path)
    assert _run(monkeypatch, [*argv, "--json"], _responding(price=1.0, j2_priced=False)) == 3
    assert json.loads(capsys.readouterr().out)["status"] == "budget_stopped"


@pytest.mark.parametrize("sub", ["analyze", "probe"])
def test_a_second_judge_that_finishes_exits_0_without_a_stopped_block(tmp_path, monkeypatch, capsys, sub):
    argv = _argv(tmp_path, monkeypatch, sub)
    assert _run(monkeypatch, argv, _responding()) == 0
    judge2 = _saved(tmp_path, sub)["judge2"]
    assert "stopped" not in judge2 and judge2["n_compared"] > 0
    assert "second judge stopped" not in capsys.readouterr().err
