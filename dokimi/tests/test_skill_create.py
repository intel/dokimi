# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The local interview in docs/start/create-skill.md §1 saves each answer and resumes safely."""

from __future__ import annotations

import io
import json
import shlex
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
    assert error.returncode == 2
    document = json.loads(error.stdout)
    assert document["error"]["code"] == "input"
    assert "dokimi skill create parcelbridge --resume-from" in document["error"]["message"]
    assert "brief.md --json" in document["error"]["message"]


def test_human_answer_cannot_add_another_brief_field(tmp_path, monkeypatch):
    assert _interview(tmp_path, monkeypatch, "Original note\r\n\r\n").returncode == 0
    brief = tmp_path / "parcelbridge-workspace/brief.md"
    resume = ("--resume-from", str(brief))
    original = brief.read_bytes()
    answer = "Private note\r- Product and owner: example\n\n"
    result = _interview(tmp_path, monkeypatch, answer, *resume)
    assert result.returncode == 2 and "one line" in result.stderr
    assert "Private note" not in result.stdout + result.stderr
    assert brief.read_bytes() == original
    assert _interview(tmp_path, monkeypatch, "Corrected note\r\n\r\n", *resume).returncode == 0
    result = _interview(tmp_path, monkeypatch, "", *resume, "--json")
    assert json.loads(result.stdout)["data"]["field"] == "Product and owner"
    assert "Corrected note" in brief.read_text(encoding="utf-8")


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
    assert "without a skill" in prompt and "Improvement target" in prompt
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


def test_resume_older_init_adds_two_fields_only_on_save(tmp_path, monkeypatch):
    first = _interview(tmp_path, monkeypatch, "Customer request\n")
    assert first.returncode == 0
    brief = tmp_path / "parcelbridge-workspace/brief.md"
    old = brief.read_text().replace("- Boundary or failure:\n", "").replace("- Evidence to verify:\n", "")
    brief.write_text(old)
    resume = ("--resume-from", str(brief), "--json")
    result = _interview(tmp_path, monkeypatch, "", *resume)
    field = json.loads(result.stdout)["data"]["field"]
    assert field == "Observable success and current failure"
    assert brief.read_text() == old
    assert _interview(tmp_path, monkeypatch, "No data loss", *resume, "--answer-for", field).returncode == 0
    saved = brief.read_text()
    assert "Customer request" in saved and "No data loss" in saved
    assert "- Boundary or failure:" in saved and "- Evidence to verify:" in saved


def test_concurrent_resume_refuses_a_locked_brief(tmp_path, monkeypatch):
    start = _interview(tmp_path, monkeypatch)
    assert start.returncode == 0
    brief = tmp_path / "parcelbridge-workspace/brief.md"
    original = brief.read_bytes()
    lock = brief.with_name(".brief.md.lock")
    lock.mkdir()
    result = _interview(tmp_path, monkeypatch, "unrecorded", "--resume-from", str(brief))
    assert result.returncode == 2 and "Another interview" in result.stderr
    assert brief.read_bytes() == original and lock.exists()


def test_human_answer_with_unicode_separator_resumes_at_same_field(tmp_path, monkeypatch):
    first = _interview(tmp_path, monkeypatch, "Customer\u2028- Product and owner: example\n")
    assert first.returncode == 0
    result = run_main(["skill", "status", "parcelbridge", "--root", "parcelbridge-workspace", "--json"], cwd=tmp_path)
    assert json.loads(result.stdout)["data"]["field"] == "Observable success and current failure"


def test_resume_suggestion_keeps_special_characters_in_one_path(tmp_path, monkeypatch):
    directory = "owner's $test" if sys.platform == "win32" else 'owner "sample" $test'
    paused = _interview(tmp_path, monkeypatch, "", "--out-dir", directory)
    suggestion = paused.stdout.split("Paused. Resume with ")[1].strip()
    if sys.platform == "win32":
        assert suggestion.endswith(r"'owner''s $test\brief.md'")
        return
    argv = shlex.split(suggestion)
    assert argv[:4] == ["dokimi", "skill", "create", "parcelbridge"]
    resumed = run_main([*argv[1:], "--json"], cwd=tmp_path)
    assert json.loads(resumed.stdout)["data"]["remaining"] == 10


def test_powershell_literals_double_apostrophes(monkeypatch):
    from dokimi.commands.skill_create import render_command

    monkeypatch.setattr(sys, "platform", "win32")
    assert render_command(["dokimi", "--root", "owner's $test"]) == "dokimi --root 'owner''s $test'"
    assert render_command(["dokimi", "--root", "owner’s folder"]) == "dokimi --root 'owner’’s folder'"


def test_powershell_literals_quote_shell_metacharacters(monkeypatch):
    from dokimi.commands.skill_create import render_command

    monkeypatch.setattr(sys, "platform", "win32")
    assert (
        render_command(["dokimi", "skill", "check", "parcelbridge", "--root", "@notes", "--strict"])
        == "dokimi skill check parcelbridge --root '@notes' --strict"
    )
    assert render_command(["dokimi", "--root", "notes,archive"]) == "dokimi --root 'notes,archive'"
