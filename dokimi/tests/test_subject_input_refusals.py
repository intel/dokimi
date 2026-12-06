# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A subject descriptor the user cannot read, and an arms file cut short, are refused naming the file (exit 2),
never a traceback (exit 5)."""

from __future__ import annotations

import errno
from pathlib import Path
from types import SimpleNamespace

import pytest

from dokimi.files import InputError
from dokimi.subjects import load_subject
from dokimi.subjects.run_plan import record_awareness

DESCRIPTOR = '{"subject": {"id": "x", "kind": "skill", "ref": "a"}, "suite": {"products": ["p"], "questions": ["q"]}}'


def _denied(self: Path, *args, **kwargs):
    raise PermissionError(errno.EACCES, "Permission denied", str(self))


def test_a_permission_error_from_the_probe_on_a_toml_descriptor_is_a_refusal(tmp_path: Path, monkeypatch):
    path = tmp_path / "subject.toml"
    path.write_text("", encoding="utf-8")
    monkeypatch.setattr(Path, "is_file", _denied)
    with pytest.raises(InputError, match="cannot read") as exc:
        load_subject(path)
    assert str(path) in str(exc.value)


def test_a_permission_error_from_the_json_read_is_a_refusal_naming_the_descriptor(tmp_path: Path, monkeypatch):
    path = tmp_path / "subject.json"
    path.write_text(DESCRIPTOR, encoding="utf-8")
    monkeypatch.setattr(Path, "read_bytes", _denied)  # root reads a chmod-000 file, so the denial is simulated
    with pytest.raises(InputError, match="cannot read") as exc:
        load_subject(path)
    assert str(path) in str(exc.value)


def test_a_permission_error_from_the_toml_read_is_a_refusal_naming_the_descriptor(tmp_path: Path, monkeypatch):
    path = tmp_path / "subject.toml"
    path.write_text("", encoding="utf-8")
    monkeypatch.setattr(Path, "read_text", _denied)
    with pytest.raises(InputError, match="cannot read") as exc:
        load_subject(path)
    assert str(path) in str(exc.value)


def test_subjects_run_refuses_an_unprobeable_descriptor_with_exit_2(tmp_path: Path, monkeypatch):
    from dokimi.cli import build_parser
    from tests.cli_refusal import refusal

    path = tmp_path / "subject.json"
    path.write_text(DESCRIPTOR, encoding="utf-8")
    monkeypatch.setattr(Path, "is_file", _denied)
    args = build_parser().parse_args(["subjects", "run", str(path)])
    with refusal() as outcome:
        args.func(args)
    assert outcome.code == 2
    assert str(path) in outcome.err and "Traceback" not in outcome.err


def test_awareness_record_refuses_a_partial_arms_file_naming_it(tmp_path: Path):
    # An interrupted cell leaves its arms file cut short: a refusal naming it, not a JSONDecodeError traceback.
    path = tmp_path / "arms.v1.json"
    path.write_text('{"schema_version": "arms.v1", "answers": [', encoding="utf-8")
    with pytest.raises(InputError, match="is not valid JSON") as exc:
        record_awareness(None, "product", [SimpleNamespace(name="cell")], ["arm"], {"cell": path})
    assert str(path) in str(exc.value) and "Expecting" in str(exc.value)


def test_awareness_record_refuses_a_malformed_arms_file_naming_it(tmp_path: Path):
    path = tmp_path / "arms.v1.json"
    path.write_text("{'not': json}", encoding="utf-8")
    with pytest.raises(InputError, match="is not valid JSON") as exc:
        record_awareness(None, "product", [SimpleNamespace(name="cell")], ["arm"], {"cell": path})
    assert str(path) in str(exc.value)


def test_a_partial_arms_refusal_is_exit_2_without_a_traceback(tmp_path: Path):
    from tests.cli_refusal import refusal

    path = tmp_path / "arms.v1.json"
    path.write_text('{"terminated": ', encoding="utf-8")
    with refusal() as outcome:  # cli.main turns an InputError into exit 2; any other exception is a traceback
        record_awareness(None, "product", [SimpleNamespace(name="cell")], ["arm"], {"cell": path})
    assert outcome.code == 2
    assert str(path) in outcome.err and "Traceback" not in outcome.err
