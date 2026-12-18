# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`arms plugin-delta` refuses an arms file whose plugin set is not a string, before it compares anything (#2038).

docs/quickstart.md ("Exit codes"): a malformed input file exits 2. `plugin_set` and `plugin_set_id` are copied into
the delta, whose schema takes a string or null; the file used to be refused at the write (exit 5, a traceback).
"""

from __future__ import annotations

import json

import pytest

from dokimi import cli
from dokimi.commands.arms import _check_delta_fields
from tests.cli_faults import _plugin_run

WRONG = [42, 1.5, True, ["a"], {"a": 1}]
FLAGS = [("--baseline", "none"), ("--plugin-json", "caveman")]


def _file(tmp_path, name, base, **changes):
    doc = json.loads(_plugin_run(base))
    for key, value in changes.items():
        if value == "__DROP__":
            doc.pop(key, None)
        else:
            doc[key] = value
    path = tmp_path / name
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def _delta(monkeypatch, tmp_path, **changes):
    """Run the command over a baseline and a plugin file; ``changes`` go to the file of ``flag``."""
    flag = changes.pop("flag")
    files = {"--baseline": _file(tmp_path, "base.json", "none"), "--plugin-json": _file(tmp_path, "plugin.json", "caveman")}
    files[flag] = _file(tmp_path, f"changed{flag}.json", dict(FLAGS)[flag], **changes)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["dokimi", "arms", "plugin-delta", "--baseline", str(files["--baseline"]),
                                     "--plugin-json", str(files["--plugin-json"]), "--out", str(tmp_path / "d.json")])
    try:
        cli.main()
    except SystemExit as exc:
        return int(exc.code or 0), files[flag]
    return 0, files[flag]


@pytest.mark.parametrize("key", ["plugin_set", "plugin_set_id", "harness"])
@pytest.mark.parametrize("value", WRONG)
def test_the_reader_check_refuses_a_value_that_is_not_a_string_or_null(key, value):
    with pytest.raises(ValueError) as exc:
        _check_delta_fields("--baseline", "b.json", {key: value})

    assert str(exc.value) == f"--baseline b.json: `{key}` is not a string or null (got {type(value).__name__})"


@pytest.mark.parametrize("artifact", [{}, {"plugin_set": None}, {"plugin_set_id": None}, {"plugin_set": "p", "plugin_set_id": "sha256:x"},
                                      {"harness": None}, {"harness": "agent"}])
def test_the_reader_check_takes_an_absent_null_or_string_value(artifact):
    _check_delta_fields("--baseline", "b.json", artifact)


@pytest.mark.parametrize("flag", [flag for flag, _ in FLAGS])
@pytest.mark.parametrize("key", ["plugin_set", "plugin_set_id", "harness"])
@pytest.mark.parametrize("value", [42, ["a"], {"a": 1}])
def test_the_command_exits_2_naming_the_file_before_it_writes(flag, key, value, tmp_path, monkeypatch, capsys):
    code, path = _delta(monkeypatch, tmp_path, flag=flag, **{key: value})

    err = capsys.readouterr().err
    assert code == 2
    assert f"Error: cannot compute plugin delta: {flag} {path}: `{key}` is not a string or null" in err
    assert "Traceback" not in err
    assert {p.name for p in tmp_path.iterdir()} == {"base.json", "plugin.json", path.name}  # no delta, no .rejected


@pytest.mark.parametrize("flag", [flag for flag, _ in FLAGS])
@pytest.mark.parametrize("change", [{"plugin_set_id": None}, {"plugin_set_id": "__DROP__"}, {"plugin_set": None}])
def test_a_null_or_absent_plugin_set_still_compares(flag, change, tmp_path, monkeypatch, capsys):
    code, _path = _delta(monkeypatch, tmp_path, flag=flag, **change)

    assert code == 0
    assert "Plugin delta:" in capsys.readouterr().out
    assert (tmp_path / "d.json").exists()
