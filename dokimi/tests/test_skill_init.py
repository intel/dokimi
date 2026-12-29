# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Check the workspace and error contracts in docs/start/create-skill.md §1."""

from __future__ import annotations

import json
import os
from importlib.resources import files
from pathlib import Path

import pytest
from cli_inprocess import run_main

from dokimi.frontmatter import parse_frontmatter_strict

LICENSE_COMMENT = "<!--\nCopyright (C) 2026 Intel Corporation\nSPDX-License-Identifier: Apache-2.0\n-->\n\n"


def test_skill_init_creates_only_the_scaffold(tmp_path):
    # A numeric name at the 64-character limit must stay a string in YAML.
    name = "1" * 64
    out = tmp_path / "new workspace"
    result = run_main(["skill", "init", name, "--out-dir", out.name], cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "AUTHORING.md" in result.stdout and "interview" in result.stdout
    assert "without a skill" in result.stdout
    guide = (out / "AUTHORING.md").read_text(encoding="utf-8")
    assert guide.index("Improvement target") < guide.index("## Write the skill")
    assert "dokimi tools compare" in guide and "Call the API directly" in guide
    assert "dokimi tools optimize" in guide and "externally graded trials" in guide

    assert {entry.name for entry in out.iterdir()} == {"AUTHORING.md", "brief.md", "skills", "evals.json"}
    assert {entry.name for entry in (out / "skills").iterdir()} == {name}
    skill = out / "skills" / name / "SKILL.md"
    assert {entry.name for entry in skill.parent.iterdir()} == {"SKILL.md"}
    templates = files("dokimi.skills").joinpath("templates")
    for path in (out / "AUTHORING.md", out / "brief.md", skill):
        source = templates.joinpath("draft.md" if path == skill else path.name)
        expected = source.read_text(encoding="utf-8").replace(LICENSE_COMMENT, "").replace("{{skill_name}}", name)
        assert path.read_text(encoding="utf-8") == expected
        assert "Intel Corporation" not in expected and "SPDX" not in expected
    meta, _ = parse_frontmatter_strict(skill.read_text(encoding="utf-8"))
    assert meta["name"] == name and meta["description"]
    expected_evals = json.dumps({"skill_name": name, "evals": []}, indent=2) + "\n"
    assert (out / "evals.json").read_text(encoding="utf-8") == expected_evals


def test_skill_init_json_reports_missing_destination(tmp_path):
    result = run_main(["skill", "init", "valid", "--json"], cwd=tmp_path)
    assert result.returncode == 2
    document = json.loads(result.stdout)
    assert document["kind"] == "skill init" and document["status"] == "failed"
    assert document["error"]["code"] == "input"
    assert "--out-dir" in document["error"]["message"]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", ["", "../outside", "upperCase", "bad--name", "end-", "a" * 65, "good\n", "café"])
def test_skill_init_refuses_invalid_names_without_creating_workspace(tmp_path, name):
    out = tmp_path / "workspace"
    result = run_main(["skill", "init", name, "--out-dir", str(out)])
    assert result.returncode == 2
    assert "Invalid skill name" in result.stderr and "single hyphens" in result.stderr
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", ["template", "templates", "site-packages", "venv"])
def test_skill_init_refuses_catalog_exclusions_before_creating_workspace(tmp_path, name):
    # The workspace in docs/start/create-skill.md §1 uses discovery from docs/external-content.md.
    out = tmp_path / "workspace"
    result = run_main(["skill", "init", name, "--out-dir", str(out)])
    assert result.returncode == 2
    assert repr(name) in result.stderr and "catalog discovery skips" in result.stderr
    assert "Choose a different skill name" in result.stderr
    assert list(tmp_path.iterdir()) == []


def test_skill_init_accepts_a_similar_name_and_strict_check_finds_it(tmp_path):
    # docs/start/create-skill.md §§1 and 4: initialize, then check from the workspace.
    name = "venv-templates"
    out = tmp_path / "workspace"
    init = run_main(["skill", "init", name, "--out-dir", str(out)])
    assert init.returncode == 0, init.stderr
    check = run_main(["skill", "check", "--root", ".", name, "--strict"], cwd=out)
    assert check.returncode == 0, check.stderr


def test_skill_init_refuses_existing_workspace_and_preserves_files(tmp_path):
    out = tmp_path / "existing"
    out.mkdir()
    brief = out / "brief.md"
    brief.write_text("Existing brief", encoding="utf-8")
    result = run_main(["skill", "init", "valid", "--out-dir", str(out)])
    assert result.returncode == 2
    assert "already exists" in result.stderr and "new --out-dir" in result.stderr
    assert list(out.iterdir()) == [brief]
    assert brief.read_text(encoding="utf-8") == "Existing brief"


def test_skill_init_refuses_dangling_workspace_symlink(tmp_path):
    out = tmp_path / "symlink"
    target = tmp_path / "missing"
    out.symlink_to(target, target_is_directory=True)
    result = run_main(["skill", "init", "valid", "--out-dir", str(out)])
    assert result.returncode == 2
    assert "already exists" in result.stderr
    assert out.is_symlink() and not target.exists()


def test_skill_init_reports_missing_workspace_parent(tmp_path):
    out = tmp_path / "missing" / "workspace"
    result = run_main(["skill", "init", "valid", "--out-dir", str(out)])
    assert result.returncode == 2
    assert "Cannot create workspace" in result.stderr
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_skill_init_reports_write_failure_even_if_cleanup_fails(tmp_path, monkeypatch, cleanup_fails):
    out = tmp_path / "workspace"
    open_file = Path.open
    remove_directory = os.rmdir

    def fail_on_workspace(path, *args, **kwargs):
        if Path(path) == out:
            raise PermissionError("cannot remove workspace")
        return remove_directory(path, *args, **kwargs)

    def fail_on_evals(self, *args, **kwargs):
        if self == out / "evals.json":
            raise PermissionError("cannot write evals")
        return open_file(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_on_evals)
    if cleanup_fails:
        monkeypatch.setattr(os, "rmdir", fail_on_workspace)
    result = run_main(["skill", "init", "valid", "--out-dir", str(out)])
    assert result.returncode == 2
    assert "cannot write evals" in result.stderr
    assert out.exists() is cleanup_fails


def test_skill_init_json_has_artifact_paths_and_zero_model_calls(tmp_path):
    out = tmp_path / "workspace"
    result = run_main(["skill", "init", "valid", "--out-dir", str(out), "--json"])
    assert result.returncode == 0, result.stderr
    document = json.loads(result.stdout)
    assert document["kind"] == "skill init" and document["status"] == "complete"
    assert document["cost"]["calls"] == 0
    assert "AUTHORING.md" in document["data"]["agent_prompt"]
    assert document["artifacts"] == {
        "authoring": str(out / "AUTHORING.md"),
        "brief": str(out / "brief.md"),
        "skill": str(out / "skills" / "valid" / "SKILL.md"),
        "evals": str(out / "evals.json"),
    }
