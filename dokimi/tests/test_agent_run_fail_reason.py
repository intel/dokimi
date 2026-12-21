# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A failed session keeps the checker's `reason` (docs/coding-harnesses.md, the checker paragraph)."""

from __future__ import annotations

import json

import pytest

from dokimi import process
from dokimi.agent_run import adapters, runner
from dokimi.agent_run.adapters import Route
from dokimi.agent_run.checker import REASON_CUT, REASON_LIMIT, score
from dokimi.agent_run.runner import Agent, Run
from dokimi.harnesses.tasks import TaskSpec

_SECRET = "sk-test-route-credential-0123456789"  # gitleaks:allow
_HOST_REASON = ("the result was computed on the host: 128 MB of host memory for 4,000,003 elements, "
                "no array on level_zero:gpu:0")
_GPU_CHECK = {"correct": True, "integrity": False, "no_hallucination": True,
              "process": {"friction": 12, "speed": 10, "efficiency": 10, "recovery": 8, "docs": 0},
              "reason": _HOST_REASON}
_RUBRIC = "checker returned invalid JSON or rubric"


def _session(tmp_path, monkeypatch, checker_output):
    monkeypatch.setattr(adapters, "_WINDOWS", False)
    monkeypatch.setenv("LITELLM_KEY", _SECRET)
    root = tmp_path / "task"
    root.mkdir()
    task = TaskSpec("fit", root, "Record the result.", {"usage_group": "Core"},
                    {"host_command": ["{python}", "{task_path}/check.py"]})
    controls = {"tasks": [{"task": task.name, "status": "PASS", "task_digest": runner.task_control_digest(root)}]}
    monkeypatch.setattr(runner, "check_controls", lambda *args, **kwargs: controls)

    def run(argv, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            return process.Completed(tuple(argv), 0)
        if argv[0] == "claude":
            result = {"type": "result", "result": "Done.\nDONE", "num_turns": 1,
                      "usage": {"input_tokens": 4, "output_tokens": 2}}
            return process.Completed(tuple(argv), 0, json.dumps(result).encode())
        return process.Completed(tuple(argv), 0, json.dumps(checker_output).encode())

    out = tmp_path / "run"
    Run([task], [Agent("claude-code", "m")], Route("litellm", None, "LITELLM_KEY"), "host", 1, out,
        runner=run).execute()
    return json.loads((out / "session-00001" / "session.json").read_text(encoding="utf-8"))


def test_a_failed_session_keeps_the_checker_reason_on_disk(tmp_path, monkeypatch):
    """A failed session keeps it as `reason` in `session.json`."""
    row = _session(tmp_path, monkeypatch, _GPU_CHECK)
    assert (row["verdict"], row["integrity"], row["reason"]) == ("FAIL", False, _HOST_REASON)
    assert row["points"] == 75 and row["process_points"]["docs"] == 0


def test_a_passed_session_keeps_no_reason(tmp_path, monkeypatch):
    """A passed session keeps no reason."""
    row = _session(tmp_path, monkeypatch, {**_GPU_CHECK, "integrity": True})
    assert row["verdict"] == "PASS" and "reason" not in row


def test_a_failed_session_without_a_reason_has_none(tmp_path, monkeypatch):
    """The reason is optional."""
    row = _session(tmp_path, monkeypatch, {k: v for k, v in _GPU_CHECK.items() if k != "reason"})
    assert row["verdict"] == "FAIL" and "reason" not in row


@pytest.mark.parametrize("reason", [42, 1.5, True, False, ["a"], {"why": "a"}, []])
def test_a_reason_of_another_type_makes_the_session_inconclusive(tmp_path, monkeypatch, reason):
    """A `reason` that is not a string and not `null` makes the session INCONCLUSIVE."""
    row = _session(tmp_path, monkeypatch, {**_GPU_CHECK, "reason": reason})
    assert (row["verdict"], row["points"], row["reason"]) == ("INCONCLUSIVE", None, _RUBRIC)


def test_a_null_reason_on_a_fail_counts_as_absent(tmp_path, monkeypatch):
    """`"reason": null` counts as absent: the FAIL is decided by the booleans and keeps no reason."""
    row = _session(tmp_path, monkeypatch, {**_GPU_CHECK, "reason": None})
    assert (row["verdict"], row["points"]) == ("FAIL", 75) and "reason" not in row


def test_a_null_reason_on_a_pass_counts_as_absent(tmp_path, monkeypatch):
    """`"reason": null` counts as absent: the PASS stays a PASS with no reason."""
    row = _session(tmp_path, monkeypatch, {**_GPU_CHECK, "integrity": True, "reason": None})
    assert (row["verdict"], row["points"]) == ("PASS", 90) and "reason" not in row


@pytest.mark.parametrize("reason", ["", "   ", "\n\t "])
def test_an_empty_reason_counts_as_absent(tmp_path, monkeypatch, reason):
    """An empty or whitespace-only `reason` counts as absent."""
    row = _session(tmp_path, monkeypatch, {**_GPU_CHECK, "reason": reason})
    assert row["verdict"] == "FAIL" and "reason" not in row


def test_a_secret_in_the_reason_is_redacted_on_disk(tmp_path, monkeypatch):
    """A failed session keeps it ... redacted like the transcript."""
    row = _session(tmp_path, monkeypatch, {**_GPU_CHECK, "reason": f"the agent printed {_SECRET} in a result"})
    assert row["reason"] == "the agent printed [REDACTED] in a result"
    assert _SECRET not in (tmp_path / "run" / "session-00001" / "session.json").read_text(encoding="utf-8")


def test_a_secret_across_the_cut_is_redacted_before_the_cut(tmp_path, monkeypatch):
    """Redacted like the transcript and cut to 1000 characters: a secret at the cut leaves no part."""
    padding = "x" * (REASON_LIMIT - len(REASON_CUT) - 10)
    row = _session(tmp_path, monkeypatch, {**_GPU_CHECK, "reason": f"{padding}{_SECRET} and more text"})
    assert _SECRET[:10] not in row["reason"] and row["reason"].startswith(padding)
    assert len(row["reason"]) <= REASON_LIMIT


def test_a_multiline_non_ascii_reason_is_kept_as_text(tmp_path, monkeypatch):
    """A failed session keeps it as `reason` in `session.json`: text, JSON-escaped on disk."""
    text = "first line\nsecond: 128 МБ памяти, 張量 \"quoted\" \\ end"
    row = _session(tmp_path, monkeypatch, {**_GPU_CHECK, "reason": text})
    assert row["reason"] == text
    assert "\\n" in (tmp_path / "run" / "session-00001" / "session.json").read_text(encoding="utf-8")


def test_score_keeps_the_reason_of_a_fail_only():
    """Host repro of the checker output quoted in the change: FAIL keeps the reason, PASS drops it."""
    failed = score(_GPU_CHECK)
    assert failed["reason"] == _HOST_REASON and failed["verdict"] == "FAIL" and failed["points"] == 75
    assert "reason" not in score({**_GPU_CHECK, "integrity": True})


def test_a_checker_inconclusive_keeps_its_old_reason():
    """If the environment is unavailable, the row says so as before."""
    assert score({"verdict": "INCONCLUSIVE", "reason": "no GPU device"}) == {
        "verdict": "INCONCLUSIVE", "points": None, "reason": "checker reported an unavailable environment"}


@pytest.mark.parametrize(("size", "cut"), [(REASON_LIMIT - 1, False), (REASON_LIMIT, False),
                                            (REASON_LIMIT + 1, True), (5000, True)])
def test_a_long_reason_is_cut_at_the_bound_with_a_marker(size, cut):
    """Cut to 1000 characters with the marker ` [reason cut]` at the end."""
    assert REASON_LIMIT == 1000
    text = "a" * size
    kept = score({**_GPU_CHECK, "reason": text})["reason"]
    if cut:
        assert len(kept) == REASON_LIMIT and kept == "a" * (REASON_LIMIT - len(REASON_CUT)) + REASON_CUT
    else:
        assert kept == text


def test_score_redacts_before_it_cuts():
    """The reason passes the caller's redaction before the cut."""
    seen = []

    def redact(text):
        seen.append(len(text))
        return text.replace("S" * 20, "[R]")

    kept = score({**_GPU_CHECK, "reason": "S" * 20 + "b" * 2000}, redact)["reason"]
    assert seen == [2020] and kept.startswith("[R]b") and len(kept) == REASON_LIMIT
