# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`content novelty view`: an unreadable or invalid --novelty or --atoms file exits 2 with a message naming it."""

from __future__ import annotations

import sys
from unittest import mock

import pytest

from dokimi.cli import build_parser
from tests.test_novelty_atoms_input import _WRONG_SHAPES


def _view(novelty, atoms, out):
    args = build_parser().parse_args([
        "content", "novelty", "view", "--novelty", str(novelty), "--atoms", str(atoms),
        "--format", "md", "--out", str(out),
    ])
    args.func(args)


def _as_reasons(reason):
    """One expected reason, or several where the Python version decides how deep nesting fails."""
    return (reason,) if isinstance(reason, str) else reason


def _err(tmp_path, novelty, atoms, capsys):
    """Run `content novelty view` through cli.main, as a user does, and return what it printed."""
    from dokimi import cli

    out = tmp_path / "annotated.md"
    argv = ["dokimi", "content", "novelty", "view", "--novelty", str(novelty), "--atoms", str(atoms),
            "--format", "md", "--out", str(out)]
    with mock.patch.object(sys, "argv", argv), pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    assert not out.exists()
    return capsys.readouterr().err


def test_a_missing_novelty_file_is_reported_as_unreadable(tmp_path, capsys):
    missing = tmp_path / "missing.json"
    assert f"cannot read {missing}" in _err(tmp_path, missing, tmp_path / "a.json", capsys)


def test_a_directory_as_novelty_is_reported_as_unreadable(tmp_path, capsys):
    assert f"cannot read {tmp_path}" in _err(tmp_path, tmp_path, tmp_path / "a.json", capsys)


@pytest.mark.parametrize("payload, reason", [
    (b"", "is not valid JSON"),
    (b"{not json", "is not valid JSON"),
    (bytes([0xFF, 0xFE]), "is not UTF-8 text"),
    (b"[1, 2]", "is not a novelty artifact: expected a JSON object"),
    (b"{}", "is not a valid novelty artifact: "),
    pytest.param(b"[" * 100000 + b"]" * 100000, ("is not valid JSON", "is not a novelty artifact: expected a JSON object", "is not a valid novelty artifact: "), id="nested_deeply"),
])
def test_a_novelty_file_that_is_not_a_novelty_artifact_is_reported_as_invalid(tmp_path, capsys, payload, reason):
    bad = tmp_path / "bad.json"
    bad.write_bytes(payload)
    err = _err(tmp_path, bad, tmp_path / "a.json", capsys)
    assert any(f"{bad} {r}" in err for r in _as_reasons(reason))


def test_a_missing_atoms_file_is_reported_as_unreadable(tmp_path, capsys):
    from dokimi.artifacts import save_artifact
    from tests.test_novelty_cli import _minimal_artifact

    novelty = tmp_path / "novelty.json"
    save_artifact("novelty", _minimal_artifact(), novelty)
    missing = tmp_path / "missing-atoms.json"
    assert f"cannot read {missing}" in _err(tmp_path, novelty, missing, capsys)


@pytest.mark.parametrize("payload, reason", [
    (b"", "is not valid JSON"),
    (b"{not json", "is not valid JSON"),
    (bytes([0xFF, 0xFE]), "is not UTF-8 text"),
    (b"[1, 2]", "is not a valid atoms file: "),
    pytest.param(b"[" * 100000 + b"]" * 100000, ("is not valid JSON", "is not a valid atoms file: "), id="nested_deeply"),
    (b'{"atoms": [{"unexpected": 1}]}', "is not a valid atoms file: "),
    (b'{"atoms": "x"}', "is not a valid atoms file: "),
    (b'{"spans": [1]}', "is not a valid atoms file: "),
])
def test_an_atoms_file_that_is_not_an_atoms_record_is_reported_as_invalid(tmp_path, capsys, payload, reason):
    from dokimi.artifacts import save_artifact
    from tests.test_novelty_cli import _minimal_artifact

    novelty = tmp_path / "novelty.json"
    save_artifact("novelty", _minimal_artifact(), novelty)
    bad = tmp_path / "atoms.json"
    bad.write_bytes(payload)
    err = _err(tmp_path, novelty, bad, capsys)
    assert any(f"{bad} {r}" in err for r in _as_reasons(reason))


def test_an_atoms_error_names_the_exception_without_its_repr_quotes(tmp_path, capsys):
    from dokimi.artifacts import save_artifact
    from tests.test_novelty_cli import _minimal_artifact

    novelty = tmp_path / "novelty.json"
    save_artifact("novelty", _minimal_artifact(), novelty)
    bad = tmp_path / "atoms.json"
    bad.write_text('{"atoms": [{"unexpected": 1}]}', encoding="utf-8")
    assert f"{bad} is not a valid atoms file: " in _err(tmp_path, novelty, bad, capsys)


@pytest.mark.parametrize("kind", [k for k in _WRONG_SHAPES if not k.startswith("bundle")])
def test_an_atoms_file_of_a_wrong_shape_is_reported_as_invalid_by_view(tmp_path, capsys, kind):
    from dokimi.artifacts import save_artifact
    from tests.test_novelty_cli import _minimal_artifact

    novelty = tmp_path / "novelty.json"
    save_artifact("novelty", _minimal_artifact(), novelty)
    bad = tmp_path / "atoms.json"
    bad.write_text(_WRONG_SHAPES[kind], encoding="utf-8")
    reasons = ("is not valid JSON", "is not a valid atoms file: ") if "nested" in kind else ("is not a valid atoms file: ",)
    err = _err(tmp_path, novelty, bad, capsys)
    assert any(f"{bad} {r}" in err for r in reasons)


def _stamped(tmp_path, ref_digest, measured_digest):
    """A novelty artifact stamped ``ref_digest`` and an atoms file stamped ``measured_digest`` (None: unstamped)."""
    import json
    from pathlib import Path

    novelty = json.loads((Path(__file__).parent / "fixtures/artifacts/novelty.v1.json").read_text())
    novelty["artifact"]["ref_digest"] = ref_digest
    atoms = {"atoms": [], "spans": [{"id": "s1", "kind": "paragraph", "text": "Foreign revision marker.",
                                     "start": 0, "end": 24}]}
    if measured_digest is not None:
        atoms["bundle"] = {"measured_digest": measured_digest}
    (tmp_path / "novelty.json").write_text(json.dumps(novelty))
    (tmp_path / "atoms.json").write_text(json.dumps(atoms))
    return tmp_path / "novelty.json", tmp_path / "atoms.json"


def test_view_refuses_an_atoms_file_of_another_revision(tmp_path, capsys):
    """#1305: J14 refuses saved intermediate output from a different input, with or without --atom-verdicts."""
    novelty, atoms = _stamped(tmp_path, "sha256:" + "a" * 64, "sha256:" + "b" * 64)
    err = _err(tmp_path, novelty, atoms, capsys)
    assert "a" * 64 in err and "b" * 64 in err


@pytest.mark.parametrize("measured", ["sha256:" + "a" * 64, None])
def test_view_renders_an_atoms_file_of_the_same_or_an_unstamped_revision(tmp_path, measured):
    """#1305: the refusal is for a stamp that differs; a matching or missing stamp still renders."""
    novelty, atoms = _stamped(tmp_path, "sha256:" + "a" * 64, measured)
    out = tmp_path / "view.md"
    _view(novelty, atoms, out)
    assert "Foreign revision marker." in out.read_text()


def test_view_refuses_foreign_atoms_even_when_the_artifact_carries_an_atoms_ref_digest(tmp_path, capsys):
    """#1305: `view` reads a novelty analysis, so only its `artifact.ref_digest` decides; a stray top-level field does not."""
    import json

    novelty, atoms = _stamped(tmp_path, "sha256:" + "a" * 64, "sha256:" + "b" * 64)
    record = json.loads(novelty.read_text())
    record["atoms_ref_digest"] = "sha256:" + "b" * 64
    novelty.write_text(json.dumps(record))
    assert "a" * 64 in _err(tmp_path, novelty, atoms, capsys)


def test_view_refuses_stamped_atoms_when_the_novelty_artifact_has_no_digest(tmp_path, capsys):
    """#1305: a stamped atoms file is not of an artifact that records no revision; the refusal names the stamp."""
    novelty, atoms = _stamped(tmp_path, None, "sha256:" + "b" * 64)
    assert "b" * 64 in _err(tmp_path, novelty, atoms, capsys)
