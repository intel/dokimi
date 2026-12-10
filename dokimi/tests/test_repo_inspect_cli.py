# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for the ``repo inspect`` command line: artifact, JSON and exit codes."""

from __future__ import annotations

import json

import pytest

from dokimi.artifacts import load_artifact, validate_artifact
from dokimi.cli import build_parser
from tests.test_repo_environment import _repo
from tests.cli_refusal import refusal


@pytest.mark.outcome("cjm-repo-inspect")
def test_cli_writes_the_artifact(tmp_path, capsys):
    root = tmp_path / "toy"
    _repo(root, {"src/a.py": "x = 1\n"})
    out = tmp_path / "env.json"
    args = build_parser().parse_args(["repo", "inspect", str(root), "--out", str(out), "--fail-on", "fail"])
    with refusal() as exc:
        args.func(args)
    assert exc.code == 1
    data = load_artifact("repo_environment", out)
    assert data["schema_version"] == "repo_environment.v1"
    text = capsys.readouterr().out
    assert "ERROR checks.test.missing" in text and "verify blocked" in text


@pytest.mark.outcome("cjm-repo-inspect")
def test_cli_json_prints_the_stamped_payload(tmp_path, capsys):
    _repo(tmp_path, {"AGENTS.md": "x"})
    args = build_parser().parse_args(["repo", "inspect", str(tmp_path), "--json"])
    args.func(args)
    data = json.loads(capsys.readouterr().out)["data"]
    assert data["schema_version"] == "repo_environment.v1"
    validate_artifact("repo_environment", data)


def test_inspect_reports_typescript_projects_outside_fixtures(tmp_path, capsys):
    """Contract §8.1: tsconfig.json is compiler project evidence, including below the checkout root."""
    _repo(tmp_path, {
        "package.json": '{"scripts":{"test":"node --test"}}',
        "packages/build/tsconfig.json": '{"compilerOptions":{"strict":true}}',
        "tsconfig.json": '{"references":[{"path":"packages/build"}]}',
        "tests/fixtures/demo/tsconfig.json": "{}",
        "node_modules/demo/tsconfig.json": "{}",
        "templates/tsconfig.example.json": "{}",
    })
    args = build_parser().parse_args(["repo", "inspect", str(tmp_path), "--json"])
    args.func(args)
    payload = json.loads(capsys.readouterr().out)["data"]
    assert [c for c in payload["checks"] if c["kind"] == "typecheck"] == [
        {"ecosystem": "node", "kind": "typecheck", "basis": "toolchain", "directory": directory,
         "evidence": path, "name": None}
        for directory, path in ((".", "tsconfig.json"), ("packages/build", "packages/build/tsconfig.json"))
    ]
    assert "checks.typecheck.missing" not in {f["rule"] for f in payload["findings"]}


@pytest.mark.outcome("cjm-repo-inspect")
@pytest.mark.parametrize("case", ["missing source", "unwritable out"])
def test_cli_exits_2_when_it_cannot_read_or_write(tmp_path, capsys, case):
    _repo(tmp_path / "toy", {"AGENTS.md": "x"})
    (tmp_path / "file").write_text("x")
    argv = ["repo", "inspect", str(tmp_path / "toy"), "--out", str(tmp_path / "file" / "env.json")]
    if case == "missing source":
        argv = ["repo", "inspect", str(tmp_path / "nope")]
    args = build_parser().parse_args(argv)
    with refusal() as exc:
        args.func(args)
    assert exc.code == 2
    prefix = "Error: " if case == "missing source" else "✗ "
    assert capsys.readouterr().err.startswith(prefix)


@pytest.mark.outcome("cjm-repo-inspect")
def test_inspect_names_a_listed_file_it_could_not_look_at(tmp_path, monkeypatch):
    """#1273: a file the plain-directory walk cannot stat is named in ``not_observed``, not left out silently."""
    import os

    from dokimi.repos.environment import inspect_repo
    from dokimi.repos.source import WorkTree

    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "AGENTS.md").write_text("x\n", encoding="utf-8")
    real = os.lstat

    def lstat(path, *a, **k):
        if os.path.basename(path) == "AGENTS.md" and os.path.basename(os.path.dirname(path)) == "sub":
            raise PermissionError(13, "denied", str(path))
        return real(path, *a, **k)

    monkeypatch.setattr(os, "lstat", lstat)
    payload = inspect_repo(WorkTree(tmp_path))
    assert ("sub/AGENTS.md: Permission denied; the file and anything it leads to are not counted"
            in payload["not_observed"])
