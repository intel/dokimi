# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json

import pytest

from dokimi.agent_run.adapters import Route
from dokimi.agent_run.authoring import propose
from dokimi.agent_run.controls import check_controls
from dokimi.agent_run.runner import Agent, Run
from dokimi.commands.eval_coverage import _controlled
from dokimi.artifacts import save_artifact
from dokimi.eval_coverage import read_labels
from dokimi.harnesses.tasks import load_task


@pytest.fixture
def task(tmp_path):
    root = tmp_path / "tasks" / "core"
    for kind, outcome in [("good", "42"), ("wrong", "41")]:
        control = root / "controls" / kind
        control.mkdir(parents=True)
        (control / "answer.txt").write_text(outcome, encoding="utf-8")
    (root / "task.toml").write_text(
        '[metadata]\nsource = "synthetic"\nusage_group = "Core"\nneeds = ["n1"]\n'
        '[verifier]\nhost_command = ["{python}", "{checker}"]\n', encoding="utf-8",
    )
    (root / "instruction.md").write_text("Compute 42.\n", encoding="utf-8")
    (root / "check.py").write_text(
        'import json\nfrom pathlib import Path\n'
        'answer = Path("answer.txt").read_text()\n'
        'print(json.dumps(dict(correct=answer == "42", integrity=True, no_hallucination=True, '
        'process=dict(friction=12, speed=10, efficiency=10, recovery=8, docs=10))))\n', encoding="utf-8",
    )
    return load_task(root)


def test_free_control_check_gates_coverage_and_expires_after_checker_change(task, tmp_path):
    record = check_controls([task], "host")
    row = record["tasks"][0]
    assert (row["status"], row["good"], row["wrong"]) == ("PASS", "PASS", "FAIL")
    assert record["mostly_synthetic"] and record["source_mix"]["synthetic"] == 1
    report = tmp_path / "controls.json"
    save_artifact("eval_controls", record, report)
    labels = read_labels(task.path.parent)
    assert _controlled(labels, task.path.parent, str(report))[0] == labels

    script = task.path / "check.py"
    script.write_text(script.read_text().replace('answer == "42"', 'answer in {"42", "41"}'), encoding="utf-8")
    assert _controlled(labels, task.path.parent, str(report))[0] == []
    blocked = Run([task], [Agent("codex", "m")], Route("litellm", None, "LITELLM_KEY"),
                  "host", 1, tmp_path / "blocked").execute()
    assert blocked["controls"]["tasks"][0]["wrong"] == "PASS"
    assert blocked["sessions"][0]["reason"] == "checker did not pass both controls"


def test_proposal_skips_covered_and_out_of_scope_needs(task, tmp_path):
    nodes = [{"id": id_, "text": text, "path_class": kind} for id_, text, kind in [
        ("n1", "Compute", "core"), ("n2", "Diagnose", "rare_critical"), ("n3", "Display", "out_of_scope"),
    ]]
    drafts = propose({"artifact_name": "fixture", "nodes": nodes}, read_labels(task.path.parent), tmp_path / "drafts", "Diagnose")
    assert [draft["need"] for draft in drafts] == ["n2"]
    draft = load_task(drafts[0]["path"])
    assert draft.metadata["needs"] == ["n2"]
    assert draft.metadata["usage_group"] == "Diagnose"
    assert "INCONCLUSIVE" in (draft.path / "check.py").read_text()


def test_owner_interview_rejects_incomplete_phrasings(tmp_path):
    key = {"product": "Fixture", "tasks": ["Fit data"], "questions": [
        {"id": str(i), "phrasings": ["What?", "How?", "When?"], "answer": "Use fit"} for i in range(10)
    ]}
    key["questions"][0]["phrasings"].pop()
    with pytest.raises(ValueError, match="phrasings"):
        save_artifact("answer_key", key, tmp_path / "rejected.json")
    key["questions"][0]["phrasings"].append("Where?")
    out = tmp_path / "answer-key.json"
    save_artifact("answer_key", key, out)
    assert json.loads(out.read_text())["questions"][0]["phrasings"][-1] == "Where?"
