# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval triggers generate --rewrite`: a permanent provider error is exit 1 with its reason and no set, not a traceback (#2036, #2063)."""

from __future__ import annotations

import pytest

from dokimi import cli, llm
from tests.exit_table_model import BY_ID, FaultModel
from tests.exit_table_rows import _cap
from tests.exit_table_rows_more import _rewrite_base, _triggers_argv


def _run(tmp_path, monkeypatch, scenario: str, capped: bool) -> int:
    argv = _triggers_argv(tmp_path, 1000.0)
    argv = argv if capped else argv[:-len(_cap(1000.0))]
    monkeypatch.delenv("DOKIMI_RESPONSE_CACHE", raising=False)
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    with llm.use_adapter(FaultModel(_rewrite_base, BY_ID[scenario], 2)):
        with pytest.raises(SystemExit) as stop:
            cli.main()
    return stop.value.code


@pytest.mark.parametrize("capped", [True, False])
@pytest.mark.parametrize("scenario", ["S3", "S4"])
def test_a_permanent_provider_error_exits_1_with_its_reason_and_writes_no_set(tmp_path, monkeypatch, capsys, scenario,
                                                                              capped):
    # docs/quickstart.md exit codes, row 1: a model call that failed is exit 1, and "a crash that escapes is 5"
    assert _run(tmp_path, monkeypatch, scenario, capped) == 1
    err = capsys.readouterr().err
    assert "Error: permanent error: invalid api key; no trigger set was written" in err
    assert "Traceback" not in err and "--max-usd cap was reached" not in err
    assert not (tmp_path / "set.json").exists()


def test_an_error_nobody_expects_is_still_a_crash(tmp_path, monkeypatch, capsys):
    assert _run(tmp_path, monkeypatch, "S7", capped=False) == 5
    assert "the provider returned something unforeseen" in capsys.readouterr().err
    assert not (tmp_path / "set.json").exists()
