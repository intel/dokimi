# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Exercise the docs/answer-formats.md positive controls through dokimi.eval.redteam."""

import argparse
import json

import pytest

from dokimi.commands.redteam import cmd_eval_redteam
from dokimi.eval.reference_checks import grade
from dokimi.files import InputError


def _questions(tmp_path, grading):
    path = tmp_path / "questions.json"
    path.write_text(json.dumps({"schema_version": "questions.v2", "questions": [
        {"id": "release-tier", "question": "Give the release tier, then explain your choice.", "grading": grading}
    ]}), encoding="utf-8")
    return argparse.Namespace(questions=path, out=tmp_path / "redteam.json", judge=None)


def test_redteam_names_the_question_when_only_wrong_answers_were_tested(tmp_path, capsys):
    grading = {"checks": [{"type": "regex", "values": [r"^Stable "]}]}
    assert grade(grading, "", "Stable: supported for six months.").passed is False
    cmd_eval_redteam(_questions(tmp_path, grading))
    out = capsys.readouterr().out
    assert "status pass" in out
    assert "Right answers were not fully tested for these questions: release-tier" in out


@pytest.mark.parametrize("pattern, blocked", [(r"^Stable ", True), (r"^Stable\b", False)])
def test_redteam_checks_every_authored_answer_with_the_reference_grader(tmp_path, capsys, pattern, blocked):
    grading = {"checks": [{"type": "regex", "values": [pattern]}, {"type": "match", "location": "any",
                                                                 "values": ["supported"]}],
               "canaries": ["Stable is supported for six months.", "Stable: supported for six months."]}
    args = _questions(tmp_path, grading)
    if blocked:
        with pytest.raises(SystemExit) as exc:
            cmd_eval_redteam(args)
        assert exc.value.code == 1
    else:
        cmd_eval_redteam(args)
    report = json.loads(args.out.read_text(encoding="utf-8"))
    assert report["status"] == ("blocked" if blocked else "pass")
    probe = report["questions"][0]["probes"]["canary"]
    assert probe["passed"] is (not blocked)
    assert report["summary"]["no_canary"] == 0
    assert ("example 2 rejected" in capsys.readouterr().out) is blocked


@pytest.mark.parametrize("canaries", [None, "Stable", [], [42], ["  "]])
def test_redteam_refuses_malformed_canaries(tmp_path, canaries):
    grading = {"checks": [{"type": "exact", "values": ["Stable"]}], "canaries": canaries}
    with pytest.raises(InputError, match=r"release-tier.*canaries"):
        cmd_eval_redteam(_questions(tmp_path, grading))


def test_redteam_warns_when_an_authored_answer_could_not_be_scored(tmp_path, capsys):
    grading = {"checks": [{"type": "regex", "values": [r"^Stable\b"]},
                          {"type": "judge", "criterion": "Correctly explains the release tier"}],
               "canaries": ["Stable: supported for six months."]}
    args = _questions(tmp_path, grading)
    cmd_eval_redteam(args)
    report = json.loads(args.out.read_text(encoding="utf-8"))
    assert report["questions"][0]["probes"]["canary"]["passed"] is None
    assert "Right answers were not fully tested for these questions: release-tier" in capsys.readouterr().out
