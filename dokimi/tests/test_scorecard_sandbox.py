# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import sys
from pathlib import Path

import pytest

from dokimi.artifacts import ArtifactValidationError, load_artifact, validate_artifact
from dokimi.cli import main, parse_args
from dokimi.files import InputError

PRODUCT = "Extension for Scikit-learn (sklearnex)"
ARTIFACT_FIXTURES = Path(__file__).with_name("fixtures") / "artifacts"


@pytest.fixture
def sandbox(tmp_path):
    profiles = ["ubuntu-pypi", "ubuntu-conda-forge", "windows-pypi", "windows-conda-forge", "intel-conda"]
    scan = {
        "scanner_version": "0.4.1", "product": PRODUCT, "date": "2026-12-14", "profiles": profiles,
        "profile_meta": {"intel-conda": {"badge": False}},
        "checks": [
            {"action": action, "check": name, "profile": profile, "verdict": verdict, "detail": "raw-diagnostic"}
            for action, name, profile, verdict in [
                (1, "install", profiles[0], "FAIL"),
                (1, "install", profiles[1], "PASS"),
                (1, "install", profiles[2], "NOT RUN"),
                (1, "install", profiles[3], "NOT RUN"),
                (1, "install", profiles[4], "PASS"),
                (2, "retired", None, "FAIL"),
                (3, "listing", None, "WARN"),
                (3, "home", None, "PASS"),
                (8, "visibility", None, "PASS"),
            ]
        ],
    }
    manifest = {"product": PRODUCT, "profiles": [{"id": p, "badge": p != "intel-conda"} for p in profiles]}
    paths = tmp_path / "scanner.json", tmp_path / "manifest.yaml"
    for path, data in zip(paths, (scan, manifest), strict=True):
        path.write_text(json.dumps(data), encoding="utf-8")
    return paths


def command(*args):
    parsed = parse_args([str(arg) for arg in args])
    parsed.func(parsed)


@pytest.mark.parametrize(("profile", "expected"), [
    ("ubuntu-pypi", "FAIL"), ("ubuntu-conda-forge", "PASS"),
    ("windows-pypi", "OPEN"), ("windows-conda-forge", "OPEN"), ("intel-conda", "PASS"),
])
def test_import_and_build(tmp_path, sandbox, profile, expected, capsys):
    release_path = tmp_path / "release-check.json"
    command("scorecard", "import-sandbox", *sandbox, "--profile", profile, "--out", release_path, "--json")
    artifact = load_artifact("release_check", release_path)
    assert json.loads(capsys.readouterr().out)["data"] == artifact
    assert artifact["actions"]["3"] == "PASS"
    assert artifact["actions"]["4"] == "INCONCLUSIVE"
    assert "raw-diagnostic" not in release_path.read_text(encoding="utf-8")
    assert next(item for item in artifact["items"] if item["item"] == "retired")["location"] == "scanner.json#/checks/5"

    observations = tmp_path / "observations.json"
    observations.write_text(json.dumps({"product": PRODUCT, "profile": profile, "findings": []}), encoding="utf-8")
    findings = tmp_path / "findings"
    command("scorecard", "findings", observations, "--release", release_path, "--out-dir", findings)
    rows = load_artifact("findings", findings / "findings.json")["findings"]
    assert next(row for row in rows if row["symptom"] == "listing · WARN")["severity"] == "minor"

    card_dir = tmp_path / "card"
    command("scorecard", "build", PRODUCT, "--profile", profile, "--release", release_path,
            "--findings", findings / "findings.json", "--out-dir", card_dir)
    card = load_artifact("ai_ready_scorecard", card_dir / "scorecard.json")
    assert card["actions"][0]["status"] == expected
    assert card["actions"][1]["findings"]
    assert card["actions"][7]["status"] == "NOT RUN"
    assert card["usage"] == [] and card["choice"] is None
    assert card["badge_eligible"] == (profile != "intel-conda")
    assert card["badge"].startswith("AI-Ready") == card["badge_eligible"]


@pytest.mark.parametrize(("field", "value", "error"), [
    ("scanner_version", "0.5", "expected a Sandbox"),
    ("product", "Other", "different products"),
    ("profiles", [], "both the scan"),
    ("profile_meta", {"intel-conda": {"badge": True}}, "badge eligibility"),
    ("checks", [{}], "invalid Sandbox"),
])
def test_invalid_import(tmp_path, sandbox, field, value, error):
    scan, manifest = sandbox
    data = json.loads(scan.read_text(encoding="utf-8"))
    scan.write_text(json.dumps({**data, field: value}), encoding="utf-8")
    out = tmp_path / "release.json"
    with pytest.raises(InputError, match=error):
        command("scorecard", "import-sandbox", scan, manifest, "--profile", "intel-conda", "--out", out)
    assert not out.exists()


@pytest.mark.parametrize("product", [None, 42])
def test_non_string_product_is_a_cli_input_error(tmp_path, sandbox, product, monkeypatch, capsys):
    """The import command returns 2 for invalid input (docs/ai-ready-scorecards.md)."""
    for path in sandbox:
        data = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**data, "product": product}), encoding="utf-8")
    out = tmp_path / "release.json"
    monkeypatch.setattr(sys, "argv", ["dokimi", "scorecard", "import-sandbox", *map(str, sandbox),
                                     "--profile", "intel-conda", "--out", str(out)])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    error = capsys.readouterr().err
    assert "product" in error and "Traceback" not in error
    assert not out.exists()


@pytest.mark.parametrize("kind", ["release_check", "ai_ready_scorecard"])
@pytest.mark.parametrize("badge", ["false", 0, None])
def test_artifact_badge_eligibility_must_be_boolean(kind, badge):
    """Diagnostic profiles use a boolean badge_eligible (docs/ai-ready-scorecards.md)."""
    artifact = load_artifact(kind, ARTIFACT_FIXTURES / f"{kind}.v1.json")
    with pytest.raises(ArtifactValidationError, match="badge_eligible"):
        validate_artifact(kind, {**artifact, "badge_eligible": badge})


@pytest.mark.parametrize("verdict", ["UNKNOWN", 0, {}])
def test_release_record_rejects_unknown_source_verdict(verdict):
    """The release record preserves scanner verdicts (docs/ai-ready-scorecards.md)."""
    kind = "release_check"
    artifact = load_artifact(kind, ARTIFACT_FIXTURES / f"{kind}.v1.json")
    artifact["items"][0]["source_verdict"] = verdict
    with pytest.raises(ArtifactValidationError, match="source_verdict"):
        validate_artifact(kind, artifact)
