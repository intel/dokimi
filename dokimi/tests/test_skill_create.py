# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The local interview in docs/start/create-skill.md §1 saves each answer and resumes safely."""

from __future__ import annotations

import io
import json
import sys

from cli_inprocess import run_main


def _interview(tmp_path, monkeypatch, answers="", *options):
    monkeypatch.setattr(sys, "stdin", io.StringIO(answers))
    return run_main(["skill", "create", "parcelbridge", *options], cwd=tmp_path)


def test_resume_after_a_pause_keeps_the_original_answer(tmp_path, monkeypatch, fake_llm):
    first = _interview(tmp_path, monkeypatch, "I need the same label after a timeout.\n\n")
    assert first.returncode == 0 and "Paused" in first.stdout
    workspace = tmp_path / "parcelbridge-workspace"
    brief = workspace / "brief.md"
    assert "same label" in brief.read_text()
    assert (workspace / "AUTHORING.md").is_file()
    original = (workspace / "skills/parcelbridge/SKILL.md").read_bytes()
    assert _interview(tmp_path, monkeypatch).returncode == 2
    options = ("--resume-from", str(brief))
    answers = ["No duplicate charge", "Label team", "v1", "Changed address", "Tracking",
               "Sanitized docs only", "Fake addresses", "API v1, purchase retries", "No regressions"]
    resumed = _interview(tmp_path, monkeypatch, "\n".join(answers), *options)
    assert resumed.returncode == 0 and "AUTHORING.md" in resumed.stdout
    assert "one recent" not in resumed.stdout
    content = brief.read_text()
    assert all(answer in content for answer in answers)
    assert "same label" in content
    assert "Owner-confirmed scope and date:\n" in content
    repeat = _interview(tmp_path, monkeypatch, "unexpected edit", *options)
    assert repeat.returncode == 0 and "AUTHORING.md" in repeat.stdout
    assert brief.read_text() == content
    assert (workspace / "skills/parcelbridge/SKILL.md").read_bytes() == original
    assert not fake_llm.requests


def test_wrong_brief_or_removed_field_stops_before_writing(tmp_path, monkeypatch):
    result = _interview(tmp_path, monkeypatch, "", "--out-dir", "my work")
    assert result.returncode == 0 and "Paused" in result.stdout
    brief = tmp_path / "my work/brief.md"
    text = brief.read_text()
    for invalid in (text.replace("parcelbridge", "other"), text.replace("- Product and owner:", "")):
        brief.write_text(invalid)
        result = _interview(tmp_path, monkeypatch, "test", "--resume-from", str(brief))
        assert result.returncode == 2 and "brief.md" in result.stderr
        assert brief.read_text() == invalid


def test_concurrent_edit_is_preserved(tmp_path, monkeypatch):
    brief = tmp_path / "parcelbridge-workspace/brief.md"

    def answer(question):
        brief.write_text("Edited by the owner")
        return "Customer request"

    monkeypatch.setattr("builtins.input", answer)
    result = _interview(tmp_path, monkeypatch)
    assert result.returncode == 2 and "changed" in result.stderr
    assert brief.read_text() == "Edited by the owner"


def test_json_guides_the_agent_without_reading_or_echoing_answers(tmp_path, monkeypatch):
    def unexpected(question):
        raise AssertionError(question)

    monkeypatch.setattr("builtins.input", unexpected)
    args = ["skill", "create", "parcelbridge", "--json"]
    first = run_main(args, cwd=tmp_path)
    assert first.returncode == 0
    doc = json.loads(first.stdout)
    assert doc["kind"] == "skill create" and doc["data"]["remaining"] == 10
    brief = tmp_path / doc["artifacts"]["brief"]
    for remaining in range(10, 0, -1):
        field = doc["data"]["field"]
        assert doc["data"]["question"] and doc["data"]["remaining"] == remaining
        marker = f"- {field}:"
        brief.write_text(brief.read_text().replace(marker, marker + " expert notes"))
        resumed = run_main([*args, "--resume-from", str(brief)], cwd=tmp_path)
        assert resumed.returncode == 0 and "expert notes" not in resumed.stdout
        doc = json.loads(resumed.stdout)
    assert doc["data"]["remaining"] == 0
    assert doc["data"]["field"] is None and doc["data"]["question"] is None
    error = run_main(args, cwd=tmp_path)
    assert error.returncode == 2 and json.loads(error.stdout)["error"]["code"] == "input"


def test_unavailable_stdin_reports_how_to_resume(tmp_path, monkeypatch):
    def unavailable(question):
        raise OSError("stdin is unavailable")

    monkeypatch.setattr("builtins.input", unavailable)
    result = _interview(tmp_path, monkeypatch)
    assert result.returncode == 2
    assert "brief.md" in result.stderr and "--json" in result.stderr
    assert (tmp_path / "parcelbridge-workspace/brief.md").is_file()


def test_agent_can_complete_the_interview_through_stdin(tmp_path, monkeypatch, fake_llm):
    start = _interview(tmp_path, monkeypatch, "", "--json", "--out-dir", "my work")
    doc = json.loads(start.stdout)
    brief = tmp_path / doc["artifacts"]["brief"]
    resume = ("--resume-from", str(brief), "--json")
    for step in range(10):
        field = doc["data"]["field"]
        note = f"Example {step} – record: verified"
        submit = (*resume, "--answer-for", field)
        answer = note if step == 0 else f" {note}  \r\n"
        result = _interview(tmp_path, monkeypatch, answer, *submit)
        assert result.returncode == 0
        assert "Example " not in result.stdout + result.stderr
        doc = json.loads(result.stdout)
        assert doc["data"]["remaining"] == 9 - step
        assert doc["data"]["field"] != field
        assert f"- {field}: {note}" in brief.read_text(encoding="utf-8").splitlines()
    assert doc["data"]["field"] is None and doc["data"]["question"] is None
    prompt = doc["data"]["agent_prompt"]
    assert "AUTHORING.md" in prompt and "confirmation" in prompt and "paid" in prompt
    assert prompt in _interview(tmp_path, monkeypatch, "", "--resume-from", str(brief)).stdout
    frozen = brief.read_bytes()
    replay = _interview(tmp_path, monkeypatch, "extra answer", *submit)
    assert replay.returncode == 2 and json.loads(replay.stdout)["error"]["code"] == "input"
    assert brief.read_bytes() == frozen
    assert not fake_llm.requests


def test_answer_for_requires_json_resume_before_creating_or_editing_a_workspace(tmp_path, monkeypatch):
    submit = ("--answer-for", "Intended users and recurring task")
    start = _interview(tmp_path, monkeypatch, "ignored", "--json", *submit)
    assert start.returncode == 2 and "--resume-from" in json.loads(start.stdout)["error"]["message"]
    assert not (tmp_path / "parcelbridge-workspace").exists()
    assert _interview(tmp_path, monkeypatch, "", "--json").returncode == 0
    brief = tmp_path / "parcelbridge-workspace/brief.md"
    original = brief.read_bytes()
    text = _interview(tmp_path, monkeypatch, "ignored", "--resume-from", str(brief), *submit)
    assert text.returncode == 2 and "--json" in text.stderr
    assert brief.read_bytes() == original


def test_agent_rejects_invalid_or_stale_answers_without_advancing(tmp_path, monkeypatch):
    first = json.loads(_interview(tmp_path, monkeypatch, "", "--json").stdout)
    brief = tmp_path / first["artifacts"]["brief"]
    submit = ("--resume-from", str(brief), "--json", "--answer-for")
    field = first["data"]["field"]
    original = brief.read_bytes()
    for invalid in ("", " \t\n", "private note\nextra", "private note\n\n", "private note\rsecond"):
        result = _interview(tmp_path, monkeypatch, invalid, *submit, field)
        assert result.returncode == 2 and "one" in json.loads(result.stdout)["error"]["message"]
        assert "private note" not in result.stdout + result.stderr
        assert brief.read_bytes() == original
    assert _interview(tmp_path, monkeypatch, "original note", *submit, field).returncode == 0
    updated = brief.read_bytes()
    for wrong in (field, "Evidence to verify", "unknown", ""):
        replay = _interview(tmp_path, monkeypatch, "private note", *submit, wrong)
        assert replay.returncode == 2 and "field" in json.loads(replay.stdout)["error"]["message"]
        assert "private note" not in replay.stdout + replay.stderr
        assert brief.read_bytes() == updated


def test_agent_preserves_concurrent_edits_and_handles_closed_input(tmp_path, monkeypatch):
    first = json.loads(_interview(tmp_path, monkeypatch, "", "--json").stdout)
    brief = tmp_path / first["artifacts"]["brief"]
    args = ["skill", "create", "parcelbridge", "--resume-from", str(brief),
            "--json", "--answer-for", first["data"]["field"]]
    original = brief.read_bytes()
    closed = io.StringIO()
    closed.close()
    for stream in (None, closed):
        monkeypatch.setattr(sys, "stdin", stream)
        result = run_main(args, cwd=tmp_path)
        assert result.returncode == 2 and "stdin" in json.loads(result.stdout)["error"]["message"]
        assert brief.read_bytes() == original

    class EditedWhileReading:
        def read(self):
            brief.write_text("Owner revision", encoding="utf-8")
            return "private note"

    monkeypatch.setattr(sys, "stdin", EditedWhileReading())
    result = run_main(args, cwd=tmp_path)
    assert result.returncode == 2 and "changed" in json.loads(result.stdout)["error"]["message"]
    assert "private note" not in result.stdout + result.stderr
    assert brief.read_text() == "Owner revision"
