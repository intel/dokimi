# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A model call that failed and did not stop the run makes the command exit 1, after the result is written.

docs/quickstart.md, exit codes: exit 1 is "a model call that failed and the run went on". The four commands
(`skill routing`, `content novelty atoms|probe|analyze`) absorb a call that raises an unforeseen error; they
used to exit 0 (and `skill routing` wrote status ok) with it.
"""

from __future__ import annotations

import json
import re
import sys

import pytest

from dokimi import cli, llm
from tests.cli_paths import novelty_argv

SETTINGS = "\n\n".join(f"Setting number {i} defaults to {i * 10}." for i in range(1, 201)) + "\n"
SMALL = "\n\n".join(f"Setting number {i} defaults to {i * 10}." for i in range(1, 7)) + "\n"


class Unforeseen(Exception):
    """An exception type nothing in dokimi expects (not a litellm one)."""


def _atoms_reply(prompt: str) -> str:
    rows = [{"statement": f"{sid} holds a default.", "question": f"What of {sid}?", "answer": "a value",
             "kind": "proposition", "tags": [], "span_ids": [sid]}
            for sid in re.findall(r"^\[(s\d+)\]", prompt, flags=re.M)]
    return json.dumps(rows)


def _respond(fail_on: str | None = None, nth: int = 2):
    """Answers each prompt by what it asks; the ``nth`` prompt containing ``fail_on`` (any, when None) raises."""
    seen: list[str] = []

    def respond(request):
        prompt = llm.prompt_text(request)
        if fail_on is None or fail_on in prompt:
            seen.append(prompt)
            if len(seen) == nth:
                raise Unforeseen("the provider returned something unforeseen")
        if "Extract the checkable knowledge" in prompt:
            return _atoms_reply(prompt)
        if "Reword each question" in prompt or "Rewrite each statement" in prompt:
            count = len(re.findall(r"^\d+\. ", prompt, flags=re.M))
            return json.dumps([f"Which value does setting {i} take by default?" for i in range(count)])
        if "verdict" in prompt:
            return json.dumps({"verdict": "correct_complete"})
        return json.dumps({"pick": 1})

    return respond


def _run(monkeypatch, argv, respond) -> int | str | None:
    monkeypatch.setattr(sys, "argv", ["dokimi", *argv])
    with llm.use_adapter(llm.FakeAdapter(respond=respond)):
        try:
            cli.main()
        except SystemExit as stop:
            return stop.code
    return 0


def _routing_argv(tmp_path):
    for name, desc in {"a": "profile a binary with perf", "b": "tune a database"}.items():
        (tmp_path / name).mkdir()
        (tmp_path / name / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: {desc}\n---\n\n# B\n", encoding="utf-8")
    queries = tmp_path / "q.json"
    queries.write_text(json.dumps(["profile a binary", "tune a slow query", "record a perf profile"]),
                       encoding="utf-8")
    out = tmp_path / "routing.json"
    return [*novelty_argv("routing"), f"skill:{tmp_path / 'a'}", "--competitors", f"skill:{tmp_path / 'b'}",
            "--queries", str(queries), "--model", "m", "--out", str(out)], out


def test_skill_routing_with_one_failed_call_writes_a_partial_result_and_exits_1(tmp_path, monkeypatch, capsys):
    argv, out = _routing_argv(tmp_path)
    assert _run(monkeypatch, argv, _respond(nth=2)) == 1
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["status"] == "partial"
    assert (result["model"]["n_failed"], result["model"]["n_calls"]) == (1, 3)
    assert "1 of 3 model call(s) failed (first error: the provider returned something unforeseen)" in capsys.readouterr().err


def test_skill_routing_without_a_failed_call_exits_0_with_status_ok(tmp_path, monkeypatch):
    argv, out = _routing_argv(tmp_path)
    assert _run(monkeypatch, argv, _respond(nth=99)) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["status"] == "ok"


def test_skill_routing_json_reports_a_failed_call_as_partial_and_still_exits_1(tmp_path, monkeypatch, capsys):
    argv, out = _routing_argv(tmp_path)
    assert _run(monkeypatch, [*argv, "--json"], _respond(nth=2)) == 1
    document = json.loads(capsys.readouterr().out)
    assert document["status"] == "partial"
    assert "1 of 3 model call(s) failed" in document["reason"]
    assert json.loads(out.read_text(encoding="utf-8"))["status"] == "partial"


def test_skill_routing_json_of_a_clean_run_is_complete_and_of_a_capped_run_budget_stopped(
        tmp_path, monkeypatch, capsys):
    from dokimi.metrics.usage import UsageRecord

    argv, _ = _routing_argv(tmp_path)
    assert _run(monkeypatch, [*argv, "--json"], _respond(nth=99)) == 0
    clean = json.loads(capsys.readouterr().out)
    assert (clean["status"], clean["reason"]) == ("complete", None)
    (tmp_path / "q.json").write_text(json.dumps(["profile a binary", "tune a slow query",
                                                 "record a perf profile", "add an index"]), encoding="utf-8")
    monkeypatch.setattr(llm, "llm_call_with_usage", lambda prompt, model, **_kw: ('{"pick": 1}', UsageRecord(cost_usd=0.6)))
    assert _run(monkeypatch, [*argv, "--json", "--max-usd", "1"], _respond(nth=99)) == 3
    capped = json.loads(capsys.readouterr().out)
    assert capped["status"] == "budget_stopped"
    assert capped["reason"].startswith("spend cap reached")


def test_a_failed_call_that_a_cap_stop_meets_still_exits_1_for_skill_routing(tmp_path, monkeypatch):
    from dokimi.metrics.usage import UsageRecord

    argv, out = _routing_argv(tmp_path)
    (tmp_path / "q.json").write_text(json.dumps(["profile a binary", "tune a slow query",
                                                 "record a perf profile", "add an index"]), encoding="utf-8")
    calls: list[str] = []

    def stub(prompt, model, **_kwargs):
        calls.append(prompt)
        if len(calls) == 1:
            raise Unforeseen("rate limited")
        return '{"pick": 1}', UsageRecord(cost_usd=0.6)

    monkeypatch.setattr(llm, "llm_call_with_usage", stub)
    monkeypatch.setattr(sys, "argv", ["dokimi", *argv, "--max-usd", "1"])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    assert stop.value.code == 1
    assert "1 of 3 model call(s) failed" in str(stop.value)
    assert json.loads(out.read_text(encoding="utf-8"))["partial"]["reason"] == "spend_cap"


def _atoms_argv(tmp_path, text):
    artifact = tmp_path / "rows.md"
    artifact.write_text(text, encoding="utf-8")
    return [*novelty_argv("atoms"), "--artifact", str(artifact), "--model", "m",
            "--out", str(tmp_path / "atoms.json")], artifact


def test_novelty_atoms_with_a_failed_extraction_call_writes_atoms_json_and_exits_1(tmp_path, monkeypatch, capsys):
    argv, _ = _atoms_argv(tmp_path, SETTINGS)
    assert _run(monkeypatch, argv, _respond(nth=2)) == 1
    record = json.loads((tmp_path / "atoms.json").read_text(encoding="utf-8"))
    assert len(record["extraction"]["unread_span_ids"]) == 25
    assert "25 of 200 spans were lost to extraction calls that failed" in capsys.readouterr().err


def test_novelty_atoms_without_a_failed_call_exits_0(tmp_path, monkeypatch):
    argv, _ = _atoms_argv(tmp_path, SETTINGS)
    assert _run(monkeypatch, argv, _respond(nth=10_000)) == 0  # more than the 99 calls the 200 spans make


def _probe_argv(tmp_path, monkeypatch):
    argv, artifact = _atoms_argv(tmp_path, SMALL)
    assert _run(monkeypatch, argv, _respond(nth=99)) == 0
    return [*novelty_argv("probe"), "--artifact", str(artifact), "--atoms", str(tmp_path / "atoms.json"),
            "--model", "m", "--judge-model", "j", "--out", str(tmp_path / "probes.json")]


def test_novelty_probe_with_a_failed_wording_call_writes_probes_json_and_exits_1(tmp_path, monkeypatch, capsys):
    argv = _probe_argv(tmp_path, monkeypatch)
    assert _run(monkeypatch, argv, _respond("Rewrite each statement", nth=1)) == 1
    assert json.loads((tmp_path / "probes.json").read_text(encoding="utf-8"))["paired"]
    assert "1 wording call(s) failed (last error: Unforeseen: the provider returned something unforeseen)" in capsys.readouterr().err


def test_novelty_probe_with_a_wording_transport_raising_value_error_is_a_failed_call_and_exits_1(
        tmp_path, monkeypatch, capsys):
    argv = _probe_argv(tmp_path, monkeypatch)

    def respond(request):
        if "Rewrite each statement" in llm.prompt_text(request):
            raise ValueError("provider failure")
        return _respond(nth=99)(request)

    assert _run(monkeypatch, argv, respond) == 1
    assert "1 wording call(s) failed (last error: ValueError: provider failure)" in capsys.readouterr().err


def test_novelty_probe_with_a_malformed_wording_reply_is_no_failed_call_and_exits_0(tmp_path, monkeypatch):
    argv = _probe_argv(tmp_path, monkeypatch)

    def respond(request):
        prompt = llm.prompt_text(request)
        return "not a json array" if "Rewrite each statement" in prompt else _respond(nth=99)(request)

    assert _run(monkeypatch, argv, respond) == 0
    assert (tmp_path / "probes.json").exists()


def test_a_wording_reply_cut_at_the_output_ceiling_is_no_failed_call():
    from dokimi.metrics.usage import UsageRecord
    from dokimi.novelty.client import LLMClient
    from dokimi.novelty.probes import _generate

    client = LLMClient(model="m", transport=lambda prompt, system: ('["a", "b', UsageRecord(truncated=True)))
    failed: list[str] = []
    assert _generate(client, "Reword each question:\n{questions}", ["q1", "q2"], failed) == ["", ""]
    assert failed == []


def test_novelty_probe_without_a_failed_call_exits_0(tmp_path, monkeypatch):
    argv = _probe_argv(tmp_path, monkeypatch)
    assert _run(monkeypatch, argv, _respond(nth=99)) == 0


def _analyze_argv(tmp_path):
    artifact = tmp_path / "rows.md"
    artifact.write_text(SMALL, encoding="utf-8")
    return [*novelty_argv("analyze"), "--artifact", str(artifact), "--model", "m", "--judge-model", "j",
            "--out-dir", str(tmp_path / "out")]


def test_novelty_analyze_with_a_failed_wording_call_writes_its_artifact_and_exits_1(tmp_path, monkeypatch, capsys):
    argv = _analyze_argv(tmp_path)
    assert _run(monkeypatch, argv, _respond("Rewrite each statement", nth=1)) == 1
    artifact = json.loads((tmp_path / "out" / "novelty.json").read_text(encoding="utf-8"))
    assert any("1 wording call(s) failed" in warning for warning in artifact["warnings"])
    assert "1 wording call(s) failed" in capsys.readouterr().err


def test_novelty_analyze_without_a_failed_call_exits_0(tmp_path, monkeypatch):
    assert _run(monkeypatch, _analyze_argv(tmp_path), _respond(nth=99)) == 0


FAILED = "1 wording call(s) failed (last error: Unforeseen: x)"


@pytest.mark.parametrize("failed, code", [("", 3), (FAILED, 1)])
def test_a_probe_the_cap_stopped_exits_1_when_a_call_failed_too(tmp_path, failed, code):
    from dokimi.commands.novelty_budget import save_probe_run

    with pytest.raises(SystemExit) as stop:
        save_probe_run({"runs": []}, tmp_path / "probes.json", done=1, not_run=1,
                       stop=("spend_cap", "cap"), failed=failed)
    assert stop.value.code == code
    assert str(stop.value).endswith(f"; {FAILED}, so this exits 1") == bool(failed)


@pytest.mark.parametrize("failed, code", [("", 3), (FAILED, 1)])
def test_an_atoms_run_the_cap_stopped_exits_1_when_a_call_failed_too(tmp_path, monkeypatch, failed, code):
    from dokimi.commands.novelty_budget import save_atoms_run
    from dokimi.novelty import atoms as atoms_mod

    monkeypatch.setattr(atoms_mod, "save_atoms", lambda *args, **kwargs: None)
    with pytest.raises(SystemExit) as stop:
        save_atoms_run([], [], tmp_path / "atoms.json", {"reason": "spend_cap", "message": "cap"}, failed=failed)
    assert stop.value.code == code


@pytest.mark.parametrize("failed_spans, code", [(0, 3), (2, 1)])
def test_an_analyze_the_cap_stopped_exits_1_when_extraction_calls_failed_too(tmp_path, failed_spans, code):
    from types import SimpleNamespace

    from dokimi.commands.novelty_budget import save_analyze_partial

    extraction = SimpleNamespace(failed_spans=failed_spans, call_error="Unforeseen: x")
    partial = {"reason": "spend_cap", "message": "the measurement stopped"}
    result = SimpleNamespace(partial=partial, artifact={"runs": []}, extraction=extraction, probe_set=None,
                             spans=[1, 2, 3])
    with pytest.raises(SystemExit) as stop:
        save_analyze_partial(result, tmp_path / "novelty.json")
    assert stop.value.code == code
    assert ("2 of 3 spans were lost to extraction calls that failed" in str(stop.value)) == bool(failed_spans)
