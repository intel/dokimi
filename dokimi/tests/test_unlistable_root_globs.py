# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1389: a root directory a glob must list but cannot is an error naming it, not an empty result."""

from __future__ import annotations

import os
import stat
from contextlib import contextmanager
from pathlib import Path

import pytest

from dokimi.agent_profiles import discover_agent_profiles
from dokimi.cli import build_parser
from dokimi.digest_entries import pack_files
from dokimi.harnesses import load_task
from dokimi.harnesses.benchflow import treatment_names
from dokimi.harnesses.registry import create_harness
from dokimi.report.summary import expand_inputs
from dokimi.skills.formats import classify
from tests.cli_refusal import refusal


@contextmanager
def unlistable(path: Path):
    """``path`` at mode 111 for the block: a process that is not root cannot list it."""
    path.chmod(0o111)
    try:
        try:
            os.listdir(path)
        except PermissionError:
            yield
        else:
            pytest.skip("this process lists a mode 111 directory (root)")
    finally:
        path.chmod(0o700)


@contextmanager
def unsearchable(path: Path):
    """``path`` at mode 0 for the block: a process that is not root cannot look a name up in it."""
    path.chmod(0)
    try:
        try:
            os.stat(path / "SKILL.md")
        except PermissionError:
            yield
        else:
            pytest.skip("this process searches a mode 0 directory (root)")
    finally:
        path.chmod(0o700)


def _task(root: Path):
    """A task that ships no skills of its own, as ``benchflow-skill:<agent>:<dir>`` names the dir."""
    task = root / "sb-task"
    for sub in ("environment", "oracle", "verifier"):
        (task / sub).mkdir(parents=True)
    (task / "task.md").write_text("---\nschema_version: '1.3'\nagent:\n  timeout_sec: 600\n---\nDo it.\n", encoding="utf-8")
    return load_task(task)


def _write(root: Path, rel: str, text: str = "x\n") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _packs(root: Path) -> Path:
    _write(root, "a/SKILL.md", "---\nname: alpha\n---\nx\n")
    _write(root, "b/SKILL.md", "---\nname: beta\n---\nx\n")
    return root


def test_benchflow_treatment_names_refuse_a_root_they_cannot_list(tmp_path: Path):
    root = _packs(tmp_path / "skills")
    assert treatment_names(root) == frozenset({"a", "alpha", "b", "beta"})
    assert treatment_names(tmp_path / "missing") is None
    with unlistable(root), pytest.raises(PermissionError, match="skills"):
        treatment_names(root)


def test_benchflow_treatment_names_still_find_a_pack_in_a_child_directory_that_cannot_be_listed(tmp_path: Path):
    root = _packs(tmp_path / "skills")
    with unlistable(root / "a"):
        assert treatment_names(root) == frozenset({"a", "alpha", "b", "beta"})


def test_a_pack_in_a_child_that_cannot_be_searched_is_refused_not_dropped(tmp_path: Path, monkeypatch):
    root = _packs(tmp_path / "skills")
    (root / "loop").mkdir()
    (root / "loop" / "SKILL.md").symlink_to("SKILL.md")
    (root / "empty").mkdir()
    (root / "file-child").write_text("x", encoding="utf-8")

    def is_file_as_python_3_14(self: Path) -> bool:  # 3.14 gives False for any OSError
        try:
            return stat.S_ISREG(self.stat().st_mode)
        except OSError:
            return False

    monkeypatch.setattr(Path, "is_file", is_file_as_python_3_14)
    assert [p.parent.name for p in pack_files(root, "SKILL.md")] == ["a", "b"]
    with unsearchable(root / "a"), pytest.raises(PermissionError, match="SKILL.md"):
        pack_files(root, "SKILL.md")
    with unsearchable(root / "a"), pytest.raises(PermissionError, match="a"):
        treatment_names(root)


def test_benchflow_pack_check_says_the_root_cannot_be_listed(tmp_path: Path):
    root = _packs(tmp_path / "skills")
    task = _task(tmp_path)
    harness = create_harness(f"benchflow-skill:a:{root}")
    harness.run(task, output_dir=tmp_path / "o", dry_run=True)
    with unlistable(root), pytest.raises(ValueError, match=r"cannot list .*skills: Permission denied") as err:
        harness.run(task, output_dir=tmp_path / "o", dry_run=True)
    assert "holds no" not in str(err.value)


def test_benchflow_pack_check_finds_a_pack_in_a_child_directory_that_cannot_be_listed(tmp_path: Path):
    root = _packs(tmp_path / "skills")
    task = _task(tmp_path)
    with unlistable(root / "a"):
        result = create_harness(f"benchflow-skill:a:{root}").run(task, output_dir=tmp_path / "o", dry_run=True)
    assert result.returncode == 0 and "--skills-dir" in result.command


def _bundle(root: Path) -> Path:
    _write(root, "gemini-extension.json", '{"name": "g", "description": "d"}')
    _write(root, "skills/a/SKILL.md")
    _write(root, "skills/c/SKILL.md")
    return root / "gemini-extension.json"


def test_a_plugin_manifest_counts_its_skills_and_refuses_a_skills_directory_it_cannot_list(tmp_path: Path):
    manifest = _bundle(tmp_path / "bundle")
    assert classify(manifest).details["skills"] == 2
    with unlistable(manifest.parent / "skills"), pytest.raises(PermissionError, match="skills"):
        classify(manifest)
    with unlistable(manifest.parent / "skills" / "a"):
        assert classify(manifest).details["skills"] == 2


def test_a_claude_plugin_refuses_a_declared_skills_directory_it_cannot_list(tmp_path: Path):
    bundle = tmp_path / "bundle"
    _write(bundle, ".claude-plugin/plugin.json", '{"name": "p", "skills": "./packs"}')
    _write(bundle, "packs/a/SKILL.md")
    manifest = bundle / ".claude-plugin" / "plugin.json"
    assert classify(manifest).details["skills"] == 1
    with unlistable(bundle / "packs"), pytest.raises(PermissionError, match="packs"):
        classify(manifest)
    manifest.write_text('{"name": "p", "skills": ["./packs/a"]}', encoding="utf-8")  # a path that is one skill is not listed
    with unlistable(bundle / "packs" / "a"):
        assert classify(manifest).details["skills"] == 1


def test_report_inputs_expand_a_directory_into_its_json_files_and_refuse_one_they_cannot_list(tmp_path: Path):
    directory = tmp_path / "d"
    _write(directory, "b.json")
    _write(directory, "a.json")
    _write(directory, "notes.txt")
    empty = tmp_path / "e"
    empty.mkdir()
    assert expand_inputs([str(directory), str(empty)]) == [directory / "a.json", directory / "b.json", empty]
    with unlistable(directory), pytest.raises(PermissionError, match=str(directory)):
        expand_inputs([str(directory)])


def test_report_summary_exits_2_naming_an_input_directory_it_cannot_list(tmp_path: Path):
    directory = tmp_path / "d"
    _write(directory, "a.json", "{}")
    args = build_parser().parse_args(["report", "summary", str(directory)])
    with unlistable(directory), refusal() as out:
        args.func(args)
    assert out.code == 2 and f"cannot list {directory}: Permission denied" in out.err


def test_report_summary_exits_2_for_only_directories_with_no_json_file_and_reads_one_beside_a_file(tmp_path: Path):
    empty = tmp_path / "e"
    empty.mkdir()
    args = build_parser().parse_args(["report", "summary", str(empty)])
    with refusal() as out:
        args.func(args)
    assert out.code == 2 and f"no *.json file to summarize in {empty}" in out.err
    document = _write(tmp_path, "d.json", "{}")
    assert [p.name for p in expand_inputs([str(empty), str(document)])] == ["e", "d.json"]


def test_agent_profiles_refuse_a_directory_they_cannot_list(tmp_path: Path):
    _write(tmp_path, "a.md", "---\nid: a\n---\nYou are a.\n")
    assert [p.id for p in discover_agent_profiles(tmp_path)] == ["a"]
    assert discover_agent_profiles(tmp_path / "missing") == []
    with unlistable(tmp_path), pytest.raises(PermissionError, match=tmp_path.name):
        discover_agent_profiles(tmp_path)


def test_catalog_list_of_subjects_exits_2_naming_a_root_it_cannot_list(tmp_path: Path, capsys):
    _write(tmp_path, "a.toml", "x = 1\n")
    args = build_parser().parse_args(["catalog", "list", "--kind", "subject", "--subjects-root", str(tmp_path)])
    args.func(args)
    assert capsys.readouterr().out.startswith(f"{tmp_path / 'a.toml'}\tERROR")
    with unlistable(tmp_path), refusal() as out:
        args.func(args)
    assert out.code == 2 and f"--subjects-root cannot be listed: {tmp_path}: Permission denied" in out.err
