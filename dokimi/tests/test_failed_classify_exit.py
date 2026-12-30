# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A value-judgment or conflict-check call that raised makes `skill novelty analyze` exit 1 after the artifact is written (#1772).

docs/quickstart.md, exit codes: exit 1 is "a model call that failed and the run went on". The atoms of a failed
batch stay unjudged or unchecked, with the warning in `novelty.json` as before; a reply that did not parse, was
empty or had no usable row is not a failed call and exits 0.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from dokimi import llm
from dokimi.novelty.atoms import Atom
from dokimi.novelty.batching import ask_in_batches
from dokimi.novelty.classify import ClassifyReport, detect_conflicts, judge_value
from dokimi.novelty.client import LLMClient, SpendCapReached
from tests.failed_call_helpers import Unforeseen, _analyze_argv, _respond, _run

BROKEN = Unforeseen("the provider broke")
VALUE = "For each numbered statement, judge how it functions"
CONFLICT = "Find pairs of statements below"


def _responding(marker: str, *, raises: Exception | None = None, reply: str | None = None):
    """Every prompt that contains ``marker`` raises ``raises`` or gets ``reply``; the others get their usual reply."""
    usual = _respond(nth=10_000)

    def respond(request):
        if marker in llm.prompt_text(request):
            if raises is not None:
                raise raises
            return reply
        return usual(request)

    return respond


def _warnings(tmp_path) -> list[str]:
    return json.loads((tmp_path / "out" / "novelty.v1.json").read_text(encoding="utf-8"))["warnings"]


def test_analyze_with_a_raised_value_call_writes_its_artifact_and_exits_1(tmp_path, monkeypatch, capsys):
    assert _run(monkeypatch, _analyze_argv(tmp_path), _responding(VALUE, raises=BROKEN)) == 1
    assert any("6 of 6 atoms got no need/scaffolding verdict" in warning for warning in _warnings(tmp_path))
    err = capsys.readouterr().err
    assert "1 value/conflict call(s) failed (last error: value call: Unforeseen: the provider broke)" in err
    assert "so this exits 1" in err


def test_analyze_with_a_raised_conflict_call_writes_its_artifact_and_exits_1(tmp_path, monkeypatch, capsys):
    assert _run(monkeypatch, _analyze_argv(tmp_path), _responding(CONFLICT, raises=BROKEN)) == 1
    assert any("6 of 6 atoms were not checked for conflicts" in warning for warning in _warnings(tmp_path))
    assert ("1 value/conflict call(s) failed (last error: conflict call: Unforeseen: the provider broke)"
            in capsys.readouterr().err)


@pytest.mark.parametrize("marker, reply", [
    (VALUE, "not json at all"), (VALUE, ""), (VALUE, "[]"), (VALUE, '[{"n": 1, "needed": "yes"}]'),
    (CONFLICT, "not json at all"), (CONFLICT, ""), (CONFLICT, '{"conflicts": "none"}'),
    (CONFLICT, '{"conflicts": [{"a": 1, "b": 1}]}'),
])
def test_analyze_with_an_unusable_value_or_conflict_reply_is_no_failed_call_and_exits_0(
        tmp_path, monkeypatch, marker, reply):
    assert _run(monkeypatch, _analyze_argv(tmp_path), _responding(marker, reply=reply)) == 0
    assert (tmp_path / "out" / "novelty.v1.json").exists()


def _atoms(n: int = 4) -> list[Atom]:
    return [Atom(statement=f"Setting {i} defaults to {i}.", question="q", answer="a", span_ids=("s1",))
            for i in range(n)]


def _client(transport) -> LLMClient:
    return LLMClient(model="m", transport=transport)


def _boom(error: Exception):
    def transport(prompt, system):
        raise error

    return transport


def test_a_batch_call_that_raised_is_kept_by_chunk_apart_from_a_reply_that_did_not_parse():
    raised = ask_in_batches(_client(_boom(BROKEN)), _atoms(), size=2, prompt=lambda chunk: "p",
                            parse=json.loads, stage="value call")
    assert raised.raised == ["value call: Unforeseen: the provider broke"] * 2
    assert raised.last_error == "Unforeseen: the provider broke"
    for reply in ("not json", "   "):
        unread = ask_in_batches(_client(lambda prompt, system, reply=reply: (reply, None)), _atoms(), size=2,
                                prompt=lambda chunk: "p", parse=json.loads)
        assert unread.failed and unread.last_error and unread.raised == []


def test_a_transport_raising_value_error_is_a_raised_batch_call():
    out = ask_in_batches(_client(_boom(ValueError("provider failure"))), _atoms(1), size=1,
                         prompt=lambda chunk: "p", parse=json.loads)
    assert out.raised == ["batch call: ValueError: provider failure"]


def test_a_failed_chunk_a_split_recovered_is_no_raised_call():
    replies = iter(["not json", '["a"]', '["b"]'])
    out = ask_in_batches(_client(lambda prompt, system: (next(replies), None)), _atoms(2), size=2,
                         prompt=lambda chunk: "p", parse=json.loads)
    assert out.retried_batches == 1 and not out.failed and out.raised == []


def test_classify_reports_keep_the_raised_calls_of_both_stages():
    report = ClassifyReport()
    judge_value(_atoms(), client=_client(_boom(BROKEN)), task="t", report=report)
    detect_conflicts(_atoms(), client=_client(_boom(BROKEN)), report=report)
    assert report.failed_calls == ["value call: Unforeseen: the provider broke",
                                   "conflict call: Unforeseen: the provider broke"]


def _raise_then_cap(error: Exception):
    calls: list[str] = []

    def transport(prompt, system):
        calls.append(prompt)
        if len(calls) == 1:
            raise error
        raise SpendCapReached("the cap was reached")

    return transport


@pytest.mark.parametrize("stage, run, note", [
    ("value", lambda atoms, client, report: judge_value(atoms, client=client, task="t", batch=2, report=report),
     "value call: Unforeseen: the provider broke"),
    ("conflict", lambda atoms, client, report: detect_conflicts(atoms, client=client, batch=2, report=report),
     "conflict call: Unforeseen: the provider broke"),
])
def test_a_cap_after_a_raised_batch_call_keeps_the_raised_note_and_still_stops(stage, run, note):
    shared: list[str] = []
    report = ClassifyReport(failed_calls=shared)
    with pytest.raises(SpendCapReached, match="the cap was reached"):
        run(_atoms(6), _client(_raise_then_cap(BROKEN)), report)
    assert shared == [note]


def test_ask_in_batches_returns_a_cap_stop_with_the_raised_notes_and_the_unasked_items():
    out = ask_in_batches(_client(_raise_then_cap(BROKEN)), _atoms(6), size=2, prompt=lambda chunk: "p",
                         parse=json.loads, stage="value call")
    assert isinstance(out.stop, SpendCapReached) and out.calls == 2
    assert out.raised == ["value call: Unforeseen: the provider broke"]
    assert len(out.failed) == 6 and out.answered == []


def test_a_long_batch_error_is_kept_to_120_characters():
    out = ask_in_batches(_client(_boom(Unforeseen("x" * 300))), _atoms(1), size=1, prompt=lambda chunk: "p",
                         parse=json.loads)
    assert out.last_error == "Unforeseen: " + "x" * 120


def test_the_failed_calls_note_names_the_value_and_conflict_calls():
    from dokimi.commands.novelty_budget import failed_calls_note

    note = failed_calls_note(classify_calls=["value call: Unforeseen: a", "conflict call: Unforeseen: b"])
    assert note == "2 value/conflict call(s) failed (last error: conflict call: Unforeseen: b)"
    assert failed_calls_note(classify_calls=[]) == ""


def test_an_analyze_the_cap_stopped_exits_1_when_a_value_call_failed_too(tmp_path):
    from dokimi.commands.novelty_budget import save_analyze_partial

    partial = {"reason": "spend_cap", "message": "the measurement stopped"}
    result = SimpleNamespace(partial=partial, artifact={"runs": []}, extraction=None, probe_set=None, spans=[],
                             classify_calls=["value call: Unforeseen: x"])
    with pytest.raises(SystemExit) as stop:
        save_analyze_partial(result, tmp_path / "novelty.json")
    assert stop.value.code == 1
    assert "1 value/conflict call(s) failed (last error: value call: Unforeseen: x)" in str(stop.value)
