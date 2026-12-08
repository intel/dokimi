# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A faithfulness or need-graph call that raised makes `skill novelty atoms` and `analyze` exit 1 after the result is written (#1599).

docs/quickstart.md, exit codes: exit 1 is "a model call that failed and the run went on". The atom stays
`unchecked` and the graph stays empty, as before; a reply that names no verdict or no node is not a failed call.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from dokimi import llm
from dokimi.novelty.atoms import Atom, verify_atoms
from dokimi.novelty.client import LLMClient
from dokimi.novelty.needs import build_need_graph
from dokimi.novelty.spans import segment
from tests.test_failed_call_exit import SETTINGS, Unforeseen, _analyze_argv, _atoms_argv, _respond, _run

BROKEN = Unforeseen("the provider broke")


def _is_verify(prompt: str) -> bool:
    return prompt.startswith("Does the source text below support the statement")


def _is_graph(prompt: str) -> bool:
    return prompt.startswith("TASK NAME:")


def _responding(stage, nth: int = 1, *, raises: Exception | None = None, reply: str | None = None):
    """The ``nth`` prompt of ``stage`` raises ``raises``, or gets ``reply``; every other prompt gets its usual reply."""
    seen: list[str] = []
    usual = _respond(nth=10_000)  # the 200 spans of SETTINGS make more than 99 calls

    def respond(request):
        prompt = llm.prompt_text(request)
        if stage(prompt):
            seen.append(prompt)
            if len(seen) == nth:
                if raises is not None:
                    raise raises
                return reply
        return usual(request)

    return respond


def test_novelty_atoms_with_a_raised_faithfulness_call_writes_atoms_json_and_exits_1(tmp_path, monkeypatch, capsys):
    argv, _ = _atoms_argv(tmp_path, SETTINGS)
    assert _run(monkeypatch, argv, _responding(_is_verify, raises=BROKEN)) == 1
    assert json.loads((tmp_path / "atoms.json").read_text(encoding="utf-8"))["atoms"]
    err = capsys.readouterr().err
    assert "1 faithfulness/need-graph call(s) failed (last error: faithfulness call: Unforeseen: the provider broke)" in err


@pytest.mark.parametrize("reply", ['{"verdict": null}', "not json at all", '["supported"]'])
def test_novelty_atoms_with_a_faithfulness_reply_naming_no_verdict_exits_0(tmp_path, monkeypatch, reply):
    argv, _ = _atoms_argv(tmp_path, SETTINGS)
    assert _run(monkeypatch, argv, _responding(_is_verify, reply=reply)) == 0
    assert (tmp_path / "atoms.json").exists()


def test_novelty_analyze_with_a_raised_need_graph_call_writes_its_artifact_and_exits_1(tmp_path, monkeypatch, capsys):
    assert _run(monkeypatch, _analyze_argv(tmp_path), _responding(_is_graph, raises=BROKEN)) == 1
    artifact = json.loads((tmp_path / "out" / "novelty.json").read_text(encoding="utf-8"))
    assert any("faithfulness/need-graph call(s) failed (last error: need graph call: Unforeseen" in warning
               for warning in artifact["warnings"])
    assert any("the need graph is empty" in warning for warning in artifact["warnings"])
    assert "1 faithfulness/need-graph call(s) failed" in capsys.readouterr().err


def test_novelty_analyze_with_a_raised_faithfulness_call_writes_its_artifact_and_exits_1(tmp_path, monkeypatch, capsys):
    assert _run(monkeypatch, _analyze_argv(tmp_path), _responding(_is_verify, raises=BROKEN)) == 1
    assert (tmp_path / "out" / "novelty.json").exists()
    assert "(last error: faithfulness call: Unforeseen: the provider broke)" in capsys.readouterr().err


@pytest.mark.parametrize("reply", ["not json at all", '{"nodes": []}', '{"nodes": "none"}'])
def test_novelty_analyze_with_an_unusable_need_graph_reply_still_warns_of_the_empty_graph_and_exits_0(
        tmp_path, monkeypatch, reply):
    assert _run(monkeypatch, _analyze_argv(tmp_path), _responding(_is_graph, reply=reply)) == 0
    artifact = json.loads((tmp_path / "out" / "novelty.json").read_text(encoding="utf-8"))
    assert any("the need graph is empty" in warning for warning in artifact["warnings"])
    assert not any("need-graph call(s) failed" in warning for warning in artifact["warnings"])


def test_novelty_analyze_the_cap_stopped_after_a_failed_faithfulness_call_exits_1(tmp_path, monkeypatch, capsys):
    from dokimi.metrics.usage import UsageRecord
    from tests.test_failed_call_exit import _atoms_reply

    raised: list[str] = []

    def stub(prompt, model, **_kwargs):
        if _is_verify(prompt) and not raised:
            raised.append(prompt)
            raise BROKEN
        reply = _atoms_reply(prompt) if "Extract the checkable knowledge" in prompt else '{"verdict": "supported"}'
        return reply, UsageRecord(cost_usd=0.6)

    monkeypatch.setattr(llm, "llm_call_with_usage", stub)
    assert _run(monkeypatch, [*_analyze_argv(tmp_path), "--max-usd", "1"], _respond(nth=10_000)) == 1
    err = capsys.readouterr().err
    assert "the faithfulness check" in err
    assert "1 faithfulness/need-graph call(s) failed (last error: faithfulness call: Unforeseen" in err
    partials = list((tmp_path / "out").glob("novelty.partial*.json"))
    assert partials
    saved = json.loads(partials[0].read_text(encoding="utf-8"))
    assert any("1 faithfulness/need-graph call(s) failed (last error: faithfulness call: Unforeseen" in warning
               for warning in saved["warnings"])


def test_novelty_analyze_the_cap_stopped_exits_1_when_a_check_call_failed_too(tmp_path):
    from dokimi.commands.novelty_budget import save_analyze_partial

    partial = {"reason": "spend_cap", "message": "the measurement stopped"}
    result = SimpleNamespace(partial=partial, artifact={"runs": []}, extraction=None, probe_set=None, spans=[],
                             check_calls=["need graph call: Unforeseen: x"])
    with pytest.raises(SystemExit) as stop:
        save_analyze_partial(result, tmp_path / "novelty.json")
    assert stop.value.code == 1
    assert "1 faithfulness/need-graph call(s) failed (last error: need graph call: Unforeseen: x)" in str(stop.value)


def _broken_client(error: Exception) -> LLMClient:
    def transport(prompt, system):
        raise error

    return LLMClient(model="m", transport=transport)


def test_verify_atoms_keeps_its_tally_and_reports_a_raised_call_only_to_a_caller_that_asks():
    spans = segment("Setting one defaults to 10.\n")
    atom = Atom(statement="s", question="q", answer="a", span_ids=(spans[0].id,))
    failed: list[str] = []
    expected = {"supported": 0, "distorted": 0, "unsupported": 0, "unchecked": 1}
    assert verify_atoms([atom], spans, client=_broken_client(BROKEN), failed=failed) == expected
    assert failed == ["faithfulness call: Unforeseen: the provider broke"]
    assert verify_atoms([atom], spans, client=_broken_client(BROKEN)) == expected


def test_build_need_graph_reports_a_raised_call_and_a_strict_one_still_raises():
    failed: list[str] = []
    assert build_need_graph("n", "d", client=_broken_client(BROKEN), failed=failed).nodes == []
    assert failed == ["need graph call: Unforeseen: the provider broke"]
    with pytest.raises(Unforeseen):
        build_need_graph("n", "d", client=_broken_client(BROKEN), strict=True, failed=failed)
    assert len(failed) == 1


def test_a_transport_raising_value_error_is_a_failed_need_graph_call_and_a_bad_reply_is_not():
    failed: list[str] = []
    build_need_graph("n", "d", client=_broken_client(ValueError("provider failure")), failed=failed)
    assert failed == ["need graph call: ValueError: provider failure"]
    garbled = LLMClient(model="m", transport=lambda prompt, system: ("no json here", None))
    build_need_graph("n", "d", client=garbled, failed=failed)
    assert len(failed) == 1
