# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Helpers of the failed-call exit tests: a provider that fails on the nth call, and argv for the novelty commands.

Shared by test_failed_call_exit.py and the tests that exit 1 after another call raised, so no test module imports
from another one.
"""

from __future__ import annotations

import json
import re
import sys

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


def _atoms_argv(tmp_path, text):
    artifact = tmp_path / "rows.md"
    artifact.write_text(text, encoding="utf-8")
    return [*novelty_argv("atoms"), "--artifact", str(artifact), "--model", "m",
            "--out", str(tmp_path / "atoms.json")], artifact


def _probe_argv(tmp_path, monkeypatch):
    argv, artifact = _atoms_argv(tmp_path, SMALL)
    assert _run(monkeypatch, argv, _respond(nth=99)) == 0
    return [*novelty_argv("probe"), "--artifact", str(artifact), "--atoms", str(tmp_path / "atoms.json"),
            "--model", "m", "--judge-model", "j", "--out", str(tmp_path / "probes.json")]


def _analyze_argv(tmp_path):
    artifact = tmp_path / "rows.md"
    artifact.write_text(SMALL, encoding="utf-8")
    return [*novelty_argv("analyze"), "--artifact", str(artifact), "--model", "m", "--judge-model", "j",
            "--out-dir", str(tmp_path / "out")]
