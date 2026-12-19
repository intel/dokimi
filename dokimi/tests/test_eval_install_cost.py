# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Paid install CLI metering on complete and partial evidence."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi import process
from dokimi.artifacts import ArtifactValidationError
from dokimi.scorecard import install_agents
from tests.install_test_support import M, StubInstallAgent, command_trace, run_cli, write_venv


def _simulate_output_error(monkeypatch: pytest.MonkeyPatch, error: str | None) -> None:
    def refuse_report(kind, data, path):
        if error == "report validation":
            raise ArtifactValidationError("simulated schema rejection")
        raise PermissionError("simulated output failure")

    write_text = Path.write_text

    def refuse_transcript(path, *args, **kwargs):
        if path.name == "transcript.jsonl":
            raise PermissionError("simulated transcript failure")
        return write_text(path, *args, **kwargs)

    if error in {"report write", "report validation"}:
        monkeypatch.setattr("dokimi.commands.eval_install.save_artifact", refuse_report)
    if error == "transcript write":
        monkeypatch.setattr(Path, "write_text", refuse_transcript)


def _fake_paid_agents(monkeypatch: pytest.MonkeyPatch, fixed_price: float | None) -> None:
    monkeypatch.setenv("LITELLM_KEY", "test-key")
    monkeypatch.setitem(M["agent_choice"], "repeats", 1)
    real_run_session = install_agents.run_session

    def run_session(manifest, session, adapter, route, output):
        final = {"type": "result", "total_cost_usd": fixed_price} if session.channel else {
            "type": "result", "total_cost_usd": 0.1, "num_turns": 3,
        }

        def reply(call):
            if call.argv[1:3] == ("-m", "venv"):
                write_venv(Path(call.argv[3]))
                return process.reply()
            if call.argv == ("agent",):
                stdout = command_trace("pip install scikit-learn-intelex") + "\n" + json.dumps(final)
                return process.reply(stdout=stdout)
            return process.reply(stdout="accelerated")

        return real_run_session(manifest, session, StubInstallAgent(), route, output,
                                runner=process.FakeRunner(reply))

    monkeypatch.setattr(install_agents, "run_session", run_session)


@pytest.mark.parametrize(("fixed_price", "error", "code"), [
    (0.15, None, 0), (None, None, 0), (0.15, "report write", 2),
    (0.15, "report validation", 5), (0.15, "transcript write", 3),
])
def test_cli_reports_paid_install_cost(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    fixed_price: float | None, error: str | None, code: int,
) -> None:
    _fake_paid_agents(monkeypatch, fixed_price)
    _simulate_output_error(monkeypatch, error)
    flags = ["--choice", "--fixed-channel", "pypi", "--agent", "claude-code=m",
             "--out-dir", str(tmp_path / "out"), "--skip-coverage", "--json"]
    assert run_cli(monkeypatch, tmp_path, [], *flags) == (code, [])
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["status"] == {0: "complete", 2: "failed", 3: "partial", 5: "failed"}[code]
    assert envelope["cost"]["spent_usd"] == (0.1 if fixed_price is None else 0.25)
    assert envelope["cost"]["calls"] == 4  # Three reported turns and one observed call.
    assert envelope["cost"]["priced"] is (fixed_price is not None)
