# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import pytest
from test_cli_json_paid_3 import _cli
from test_docker_task_md import _harbor

from dokimi.exit_codes import EXIT_FAILURE, EXIT_USAGE


@pytest.mark.parametrize(("reward", "expected"), [(0, 0), (1, 0), (None, EXIT_FAILURE)])
def test_regrade_json_records_measurement_even_after_verifier_error(tmp_path, monkeypatch, capsys, reward, expected):
    row = {"reward": reward, "returncode": 0 if reward is not None else 1,
           "metrics": {} if reward is not None else {"error": "verifier timeout"}}
    receipt = {"kind": "regrade", "data": {"result": row, "additional_model_calls": 0, "additional_model_usd": 0}}

    def grade(*args):
        print("verifier diagnostics")
        return receipt

    monkeypatch.setattr("dokimi.harnesses.regrade.regrade", grade)
    output = tmp_path / "measurement"
    code, doc = _cli(monkeypatch, capsys, "tasks", "regrade", "--task", str(_harbor(tmp_path)),
                     "--receipt", str(tmp_path / "submission.json"), "--out-dir", str(output), "--json")
    assert code == expected
    assert doc["kind"] == "tasks regrade"
    assert doc["status"] == ("complete" if reward is not None else "failed")
    assert doc["data"] == receipt
    assert doc["artifacts"] == {"regrade": str(output / "regrade.json")}
    assert doc["cost"]["calls"] == doc["cost"]["spent_usd"] == 0


def test_regrade_json_missing_receipt_is_an_input_error(tmp_path, monkeypatch, capsys):
    code, doc = _cli(monkeypatch, capsys, "tasks", "regrade", "--task", str(_harbor(tmp_path)),
                     "--receipt", str(tmp_path / "missing.json"), "--out-dir", str(tmp_path / "out"), "--json")
    assert code == EXIT_USAGE
    assert doc["kind"] == "tasks regrade"
    assert doc["error"]["code"] == "input"
    assert "missing.json" in doc["error"]["message"]


def test_regrade_human_output_identifies_artifact(tmp_path, monkeypatch, capsys):
    from dokimi import cli

    row = {"reward": 0, "returncode": 0, "metrics": {}}
    monkeypatch.setattr("dokimi.harnesses.regrade.regrade", lambda *args: {"data": {"result": row}})
    output = tmp_path / "measurement"
    monkeypatch.setattr("sys.argv", ["dokimi", "tasks", "regrade", "--task", str(_harbor(tmp_path)),
                                    "--receipt", str(tmp_path / "submission.json"), "--out-dir", str(output)])
    cli.main()
    assert f"Saved verifier-only measurement: {output / 'regrade.json'}" in capsys.readouterr().out
