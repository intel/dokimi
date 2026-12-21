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
from scripts.run_skill_pilot import main as plan_pilot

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
def test_downloaded_example_runs_offline(tmp_path, fake_llm, capsys, monkeypatch, existing_draft):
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
    ]
    checks = entry.split("## Check the draft and preview cost", 1)[1]
    assert [shlex.split(line)[1:] for line in checks.splitlines() if line.startswith("dokimi ")] == commands
    if existing_draft:
        replacement, = re.findall(r"replace `skills/parcelbridge` with `([^`]+)`", checks)
        (workspace / "skills/parcelbridge").rename(workspace / "parcelbridge")
        commands[-1][2] = replacement
    for command in commands:
        result = run_main(command, cwd=workspace)
        assert result.returncode == 0, (command, result.stdout, result.stderr)
    assert not fake_llm.requests
    questions = load_artifact("questions", workspace / "questions.json")["questions"]
    assert [question["id"] for question in questions] == ["1", "2", "3"]
    assert [len(question["grading"]["checks"]) for question in questions] == [2, 2, 2]

    preview, = [shlex.split(line) for line in checks.splitlines() if line.startswith("python ")]
    assert preview[:2] == ["python", "../dokimi-source/dokimi/scripts/run_skill_pilot.py"]
    assert (GUIDE.parents[3] / preview[1].removeprefix("../dokimi-source/")).is_file()
    assert "--execute" not in preview
    output = Path(preview[preview.index("--out-dir") + 1])
    assert output == Path("results/pilot")
    assert f"`{(output / 'pilot.md').as_posix()}`" in checks
    if existing_draft:
        preview[preview.index("--skill") + 1] = replacement
    monkeypatch.chdir(workspace)
    assert plan_pilot(preview[2:]) == 0
    plan = capsys.readouterr().out
    assert "Answer requests: 6 for 3 cases" in plan
    assert "Reference judge requests: 24" in plan
    assert "Plan only" in plan
    assert not (workspace / "results").exists()
    assert not fake_llm.requests

    with pytest.raises(SystemExit) as missing_cap:
        plan_pilot([*preview[2:], "--execute"])
    assert missing_cap.value.code == 2
    assert "--execute requires --max-usd" in capsys.readouterr().err
    assert not (workspace / "results").exists()
    assert not fake_llm.requests

    assert plan_pilot([*preview[2:], "--execute", "--max-usd", "0.00000001"]) == 2
    assert "preflight estimate is unknown or exceeds --max-usd" in capsys.readouterr().err
    assert not (workspace / "results").exists()
    assert not fake_llm.requests

    output.mkdir(parents=True)
    report = output / "pilot.md"
    report.write_text("prior evidence", encoding="utf-8")
    assert plan_pilot([*preview[2:], "--execute", "--max-usd", "1.00"]) == 2
    assert "Choose a fresh directory for each run" in capsys.readouterr().err
    assert list(output.iterdir()) == [report]
    assert report.read_text(encoding="utf-8") == "prior evidence"
    assert not fake_llm.requests
