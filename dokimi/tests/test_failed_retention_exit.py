# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A retention adjudication call that raised makes `skill shorten` and `skill novelty analyze` exit 1 after the result is written (#1773).

docs/quickstart.md, exit codes: exit 1 is "a model call that failed and the run went on". The verdict is
`error` with method `error` (not `absent`) and `llm_errors` keeps counting it; a reply that did not parse or named no
verdict is not a failed call and exits 0.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace

import pytest

from dokimi import llm
from dokimi.cli import build_parser
from dokimi.metrics.usage import UsageRecord
from dokimi.novelty import cost as novelty_cost
from dokimi.novelty.atoms import Atom, save_atoms
from dokimi.novelty.client import LLMClient
from dokimi.novelty.retention import ERROR, RetentionOracle, error_warning
from dokimi.novelty.spans import segment
from tests.failed_call_helpers import Unforeseen, _analyze_argv, _respond, _run

BROKEN = Unforeseen("the provider broke")
PARTLY = Atom(statement="alpha beta gamma delta epsilon zeta", question="q", answer="a", span_ids=("s1",))
TEXT = "alpha beta gamma unrelated words here"  # overlaps the statement by half: the adjudicator decides


def _oracle(transport) -> RetentionOracle:
    return RetentionOracle(client=LLMClient(model="m", transport=transport))


def _raise(error: Exception):
    def transport(prompt, system):
        raise error

    return transport


def test_a_raised_adjudication_is_kept_as_an_error_verdict_not_an_absent_one():
    oracle = _oracle(_raise(RuntimeError("boom")))
    verdict = oracle.verdict(PARTLY, TEXT)
    assert (verdict.verdict, verdict.method) == (ERROR, "error") and not verdict.retained
    assert (oracle.escalations, oracle.errors) == (1, 1)
    assert oracle.stats()["llm_errors"] == 1
    assert oracle.failed_calls == ["retention call: RuntimeError: boom"]
    assert "no usable verdict" in error_warning(oracle)


@pytest.mark.parametrize("reply", ["not json", '{"verdict": null}', '{"verdict": "maybe"}', ""])
def test_an_unusable_adjudication_reply_counts_in_llm_errors_but_is_no_failed_call(reply):
    oracle = _oracle(lambda prompt, system: (reply, None))
    assert oracle.verdict(PARTLY, TEXT).method == "error"
    assert oracle.errors == 1 and oracle.failed_calls == []


def _write_inputs(tmp_path) -> None:
    rows = [f"Configure module{i} with parameter{i} always." for i in range(6)]
    (tmp_path / "rows.md").write_text("# H\n\n" + "\n\n".join(rows) + "\n", encoding="utf-8")
    spans = segment((tmp_path / "rows.md").read_text(encoding="utf-8"))
    atoms = [Atom(statement=f"Configure module{i} with parameter{i} never requires restarting service{i}",
                  question="q", answer="a", span_ids=(span.id,))
             for i, span in enumerate(s for s in spans if s.kind != "heading")]
    save_atoms(atoms, spans, tmp_path / "atoms.json", extractor="e", cap=None)


def _shorten(tmp_path, monkeypatch, transport, *flags) -> int | str | None:
    real_client = novelty_cost.client
    monkeypatch.setattr(novelty_cost, "client", lambda model, provider, role, args: replace(
        real_client(model, provider, role, args), transport=transport))
    args = build_parser().parse_args([
        "content", "shorten", "--artifact", f"text:{tmp_path / 'rows.md'}",
        "--atoms", str(tmp_path / "atoms.json"), "--model", "o", *flags])
    try:
        args.func(args)
    except SystemExit as stop:
        return stop.code
    return 0


def test_shorten_with_a_raised_adjudication_writes_its_candidate_and_exits_1(tmp_path, monkeypatch, capsys):
    _write_inputs(tmp_path)
    out = tmp_path / "short.md"
    assert _shorten(tmp_path, monkeypatch, _raise(BROKEN), "--out", str(out), "--allow-unsafe") == 1
    assert out.exists()
    err = capsys.readouterr().err
    assert "retention call(s) failed (last error: retention call: Unforeseen: the provider broke)" in err
    assert f"the result is in {out}, so this exits 1" in err


@pytest.mark.parametrize("flags, has_best", [(("--allow-unsafe",), True), (("--token-budgets", "1.0"), False)],
                         ids=["with a best candidate", "with none"])
def test_shorten_without_an_out_file_says_the_result_was_printed(tmp_path, monkeypatch, capsys, flags, has_best):
    _write_inputs(tmp_path)
    assert _shorten(tmp_path, monkeypatch, _raise(BROKEN), *flags) == 1
    out = capsys.readouterr()
    assert "the result is printed above, so this exits 1" in out.err
    assert ("Best safe candidate" in out.out) is has_best


@pytest.mark.parametrize("reply", ["not json", '{"verdict": null}', '{"verdict": "maybe"}'])
def test_shorten_with_an_unusable_adjudication_reply_exits_0(tmp_path, monkeypatch, reply):
    _write_inputs(tmp_path)
    transport = lambda prompt, system=None: (reply, UsageRecord(cost_usd=0.0))  # noqa: E731 - a one-line stub of the transport's signature, not a named function
    assert _shorten(tmp_path, monkeypatch, transport, "--out", str(tmp_path / "short.md"), "--allow-unsafe") == 0
    assert (tmp_path / "short.md").exists()


def _retention_atoms(request) -> str | None:
    """Atoms whose statement only partly overlaps their span, so the oracle has to adjudicate."""
    prompt = llm.prompt_text(request)
    if "Extract the checkable knowledge" not in prompt:
        return None
    rows = [{"statement": f"Setting number {sid[1:]} defaults to a different value entirely.",
             "question": "q", "answer": "a", "kind": "proposition", "tags": [], "span_ids": [sid]}
            for sid in re.findall(r"^\[(s\d+)\]", prompt, flags=re.M)]
    return json.dumps(rows)


def _analyzing(raises: Exception | None, reply: str = '{"verdict": "retained"}'):
    usual = _respond(nth=10_000)
    asked: list[str] = []

    def respond(request):
        atoms = _retention_atoms(request)
        if atoms is not None:
            return atoms
        if llm.prompt_text(request).startswith("Can the STATEMENT be recovered"):
            asked.append("retention")
            if raises is not None:
                raise raises
            return reply
        return usual(request)

    return respond, asked


def test_analyze_with_a_raised_retention_call_writes_its_artifact_and_exits_1(tmp_path, monkeypatch, capsys):
    respond, asked = _analyzing(BROKEN)
    assert _run(monkeypatch, _analyze_argv(tmp_path), respond) == 1
    assert asked
    artifact = json.loads((tmp_path / "out" / "novelty.v1.json").read_text(encoding="utf-8"))
    assert artifact["retention"]["llm_errors"] == len(asked)
    assert f"{len(asked)} retention call(s) failed (last error: retention call: Unforeseen" in capsys.readouterr().err


def test_analyze_with_an_unusable_retention_reply_exits_0_and_counts_llm_errors(tmp_path, monkeypatch):
    respond, asked = _analyzing(None, reply="not json")
    assert _run(monkeypatch, _analyze_argv(tmp_path), respond) == 0
    artifact = json.loads((tmp_path / "out" / "novelty.v1.json").read_text(encoding="utf-8"))
    assert asked and artifact["retention"]["llm_errors"] == len(asked)


def test_the_failed_calls_note_names_the_retention_calls():
    from dokimi.commands.novelty_budget import failed_calls_note

    note = failed_calls_note(retention_calls=["retention call: Unforeseen: a", "retention call: Unforeseen: b"])
    assert note == "2 retention call(s) failed (last error: retention call: Unforeseen: b)"


def test_an_analyze_the_cap_stopped_exits_1_when_a_retention_call_failed_too(tmp_path):
    from types import SimpleNamespace

    from dokimi.commands.novelty_budget import save_analyze_partial

    partial = {"reason": "spend_cap", "message": "the shortening stopped"}
    result = SimpleNamespace(partial=partial, artifact={"runs": []}, extraction=None, probe_set=None, spans=[],
                             retention_calls=["retention call: Unforeseen: x"])
    with pytest.raises(SystemExit) as stop:
        save_analyze_partial(result, tmp_path / "novelty.json")
    assert stop.value.code == 1
    assert "1 retention call(s) failed (last error: retention call: Unforeseen: x)" in str(stop.value)
