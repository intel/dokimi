# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Check the downloadable example from the product skill quickstart."""

from __future__ import annotations

import re
import shlex
from io import BytesIO
from pathlib import Path
from stat import S_ISREG
from zipfile import ZipFile

import pytest

from cli_inprocess import run_main

from dokimi.artifacts import load_artifact
from scripts.docs.parcelbridge_example import ASSET_PATH, example_zip

GUIDE = Path(__file__).resolve().parents[1] / "docs/start/create-skill.md"
ROOT = "parcelbridge-example"


def test_archive_contains_only_the_walkthrough_files():
    guide = GUIDE.read_text(encoding="utf-8")
    payload = example_zip(guide)
    assert payload == example_zip(guide)
    with ZipFile(BytesIO(payload)) as archive:
        assert set(archive.namelist()) == {
            f"{ROOT}/README.md",
            f"{ROOT}/evals.json",
            f"{ROOT}/skills/parcelbridge/SKILL.md",
        }
        assert len(archive.infolist()) == 3
        assert all(S_ISREG(entry.external_attr >> 16) for entry in archive.infolist())
        for language, path in [("json", "evals.json"), ("markdown", "skills/parcelbridge/SKILL.md")]:
            block, = re.findall(rf"^```{language}\n(.*?)^```", guide, re.MULTILINE | re.DOTALL)
            assert archive.read(f"{ROOT}/{path}") == block.encode("utf-8")
        readme = archive.read(f"{ROOT}/README.md").decode("utf-8")
        assert "fictional" in readme
        assert "https://intel.github.io/dokimi/start/product-skill/" in readme


@pytest.mark.parametrize("language", ["json", "markdown"])
def test_missing_empty_or_ambiguous_example_refuses_publication(language):
    guide = GUIDE.read_text(encoding="utf-8")
    empty = re.sub(rf"^```{language}\n.*?^```", f"```{language}\n  \n```", guide, flags=re.MULTILINE | re.DOTALL)
    for broken in (guide.replace(f"```{language}", "```text"), guide + f"\n```{language}\nsecond\n```\n", empty):
        with pytest.raises(ValueError, match=language):
            example_zip(broken)


@pytest.mark.parametrize("existing_draft", [False, True])
def test_downloaded_example_runs_offline(tmp_path, fake_llm, existing_draft):
    """Follow docs/start/product-skill.md from the example download through the plan-only stop."""
    entry = GUIDE.with_name("product-skill.md").read_text(encoding="utf-8")
    assert f"https://intel.github.io/dokimi/{ASSET_PATH}" in entry
    assert f"cd {ROOT}\n" in entry
    guide = GUIDE.read_text(encoding="utf-8")
    with ZipFile(BytesIO(example_zip(guide))) as archive:
        archive.extractall(tmp_path)
    workspace = tmp_path / ROOT
    readme = (workspace / "README.md").read_text(encoding="utf-8")
    commands = [shlex.split(line)[1:] for line in readme.splitlines() if line.startswith("dokimi ")]
    assert [command[:2] for command in commands] == [
        ["skill", "check"],
        ["eval", "import"],
        ["eval", "leak"],
        ["skill", "pilot"],
    ]
    checks = entry.split("## Check the draft and preview cost", 1)[1]
    assert [shlex.split(line)[1:] for line in checks.splitlines() if line.startswith("dokimi ")] == commands
    if existing_draft:
        replacement, = re.findall(r"replace `skills/parcelbridge` with `([^`]+)`", checks)
        (workspace / "skills/parcelbridge").rename(workspace / "parcelbridge")
        commands[-2][2] = replacement
        commands[-1][commands[-1].index("--skill") + 1] = replacement
    *checks_argv, preview = commands
    for command in checks_argv:
        result = run_main(command, cwd=workspace)
        assert result.returncode == 0, (command, result.stdout, result.stderr)
    assert not fake_llm.requests
    questions = load_artifact("questions", workspace / "questions.json")["questions"]
    assert [question["id"] for question in questions] == ["1", "2", "3"]
    assert [len(question["grading"]["checks"]) for question in questions] == [2, 2, 2]

    assert "--execute" not in preview
    output = workspace / preview[preview.index("--out-dir") + 1]
    assert output == workspace / "results/pilot"
    assert "`results/pilot/pilot.md`" in checks
    result = run_main(preview, cwd=workspace)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "Answer requests: 6 for 3 cases" in result.stdout
    assert "Reference judge requests: 24" in result.stdout
    assert "Plan only" in result.stdout
    assert not output.parent.exists()
    assert not fake_llm.requests

    missing_cap = run_main([*preview, "--execute"], cwd=workspace)
    assert missing_cap.returncode == 2
    assert "--execute requires --max-usd" in missing_cap.stderr
    assert not output.parent.exists()
    assert not fake_llm.requests

    small_cap = run_main([*preview, "--execute", "--max-usd", "0.00000001"], cwd=workspace)
    assert small_cap.returncode == 3
    assert "preflight estimate is unknown or exceeds --max-usd" in small_cap.stderr
    assert not output.parent.exists()
    assert not fake_llm.requests

    output.mkdir(parents=True)
    report = output / "pilot.md"
    report.write_text("prior evidence", encoding="utf-8")
    occupied = run_main([*preview, "--execute", "--max-usd", "1.00"], cwd=workspace)
    assert occupied.returncode == 2
    assert "Choose a fresh directory for each run" in occupied.stderr
    assert list(output.iterdir()) == [report]
    assert report.read_text(encoding="utf-8") == "prior evidence"
    assert not fake_llm.requests
