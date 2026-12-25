# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json

import pytest

from dokimi.cli import parse_args
from dokimi.llm import Reply, prompt_text
from dokimi.metrics.usage import UsageRecord
from scripts.compare_skill_pilots import main
from scripts.run_skill_pilot import main as pilot_main


@pytest.fixture
def pilots(tmp_path, demo_skill, fake_llm, capsys):
    config = tmp_path / "promptfooconfig.json"
    config.write_text(json.dumps({
        "prompts": ["{{question}}"],
        "providers": ["openai:gpt-4.1-mini"],
        "tests": [
            {"vars": {"question": case}, "assert": [{"type": "contains", "value": "success", "weight": 0}]}
            for case in ("gain", "regression", "truncated", "kept", "missing")
        ],
    }), encoding="utf-8")
    questions = tmp_path / "questions.json"
    imported = parse_args(["eval", "import", str(config), "--out", str(questions)])
    imported.func(imported)
    command = [
        "--skill", str(demo_skill), "--questions", str(questions),
        "--model", "openai/gpt-4.1-mini", "--judge", "anthropic/claude-sonnet-4-6",
        "--execute", "--max-usd", "1",
    ]
    earlier, revised = (tmp_path / name for name in ("earlier", "revised"))

    def respond(request, *, new=False):
        text = prompt_text(request)
        case = text.splitlines()[-1]
        candidate = "demo_marker()" in text
        if candidate and case == "truncated" and new:
            return Reply("success", UsageRecord(), finish_reason="length")
        passing = (
            case == "kept"
            or (case == "gain" and new)
            or (case == "regression" and candidate and not new)
        )
        return "success" if passing else "blank"

    fake_llm.respond = respond
    assert pilot_main([*command, "--out-dir", str(earlier)]) == 0
    fake_llm.respond = lambda request: respond(request, new=True)
    assert pilot_main([*command, "--out-dir", str(revised)]) == 0
    capsys.readouterr()
    return earlier, revised


def test_compare_complete_pilots_offline(pilots, fake_llm, capsys):
    calls = len(fake_llm.requests)
    assert main([str(path) for path in pilots]) == 0
    out = capsys.readouterr().out
    assert "| 1 | Fail | Pass | Drift | Fail | Pass | Gain |" in out
    assert "| 1 | Fail | Fail | Still failing | Pass | Fail | Regression |" in out
    assert "| 1 | Fail | Fail | Still failing | Fail | Unmeasured | Unresolved |" in out
    assert "| 1 | Pass | Pass | Kept passing | Pass | Pass | Kept passing |" in out
    assert "| 1 | Fail | Fail | Still failing | Fail | Fail | Still failing |" in out
    assert "Review unresolved evidence" in out
    assert len(fake_llm.requests) == calls


@pytest.mark.parametrize(("file", "field", "value", "error"), [
    ("questions.json", "question", "different prompt", "prompt differs from the question snapshot"),
    ("questions.json", "prompt_style", None, "prompt or prompt style differs"),
    ("questions.json", "grading", {"checks": [{"type": "match", "value": "changed"}]}, "grading checks differ"),
    ("reference-scored.arms.v1.json", "provider", "anthropic", "recorded provider differs"),
    ("reference-scored.arms.v1.json", "judge_model", "other", "recorded judge_model differs"),
    ("reference-scored.arms.v1.json", "run_config", {"max_tokens": 20}, "recorded run_config differs"),
])
def test_refuses_unmatched_inputs(pilots, capsys, file, field, value, error):
    path = pilots[1] / file
    data = json.loads(path.read_text(encoding="utf-8"))
    if file == "questions.json":
        if field == "prompt_style":
            data["questions"][0].pop(field)
        else:
            data["questions"][0][field] = value
        # Remove the scoring stamp to exercise the cross-run checks. The separate
        # stamp test keeps it to exercise the within-run check.
        scored = pilots[1] / "reference-scored.arms.v1.json"
        scores = json.loads(scored.read_text(encoding="utf-8"))
        scores["reference_scoring"].pop("questions_sha256")
        scored.write_text(json.dumps(scores), encoding="utf-8")
    else:
        data[field] = value
    path.write_text(json.dumps(data), encoding="utf-8")
    assert main([str(p) for p in pilots]) == 2
    assert error in capsys.readouterr().err


def test_compare_reports_unscored_pilot_and_unknown_judge(pilots, capsys):
    (pilots[1] / "reference-scored.arms.v1.json").unlink()
    assert main([str(path) for path in pilots]) == 0
    out = capsys.readouterr().out
    assert "Settings unavailable for one or both pilots — judge_provider, judge_model." in out
    assert "| 1 | Fail | Unmeasured | Unresolved | Fail | Unmeasured | Unresolved |" in out


def test_refuses_changed_snapshot_with_original_scoring_stamp(pilots, capsys):
    path = pilots[1] / "questions.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["questions"][0]["grading"]["checks"][0]["weight"] = 2
    path.write_text(json.dumps(data), encoding="utf-8")
    assert main([str(p) for p in pilots]) == 2
    assert "question snapshot differs from the reference scoring inputs" in capsys.readouterr().err


def test_refuses_revision_claims_across_different_skill_names(pilots, capsys):
    scored = pilots[1] / "reference-scored.arms.v1.json"
    scored.write_text(scored.read_text(encoding="utf-8").replace("skill:demo-skill", "skill:alternate"), encoding="utf-8")
    assert main([str(p) for p in pilots]) == 2
    assert "skill names differ" in capsys.readouterr().err
