# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Eval prompts that name their skill: the ``evals-name-skill`` finding and ``eval triggers derive``."""

from __future__ import annotations

import json

import pytest

from dokimi.cli import build_parser
from dokimi.external import review_skill_dir
from dokimi.external.eval_naming import names_skill, read_eval_set, strip_skill_name
from dokimi.utils import InputError

NAMED = ["Use $sycl-build-debug to fix the link error in my build",
         "Using the sycl-build-debug skill, find why the kernel fails at runtime",
         "Use /sycl build debug: explain the undefined reference",
         "Fix the device compile error with sycl-build-debug."]
PLAIN = ["My SYCL program fails to link with an undefined reference"]


def _skill(tmp_path, prompts, name="sycl-build-debug"):
    skill_dir = tmp_path / name
    (skill_dir / "evals").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Debug SYCL builds. Use when a SYCL build or link fails.\n---\n\n# B\n",
        encoding="utf-8")
    (skill_dir / "evals" / "evals.json").write_text(json.dumps({
        "skill_name": name,
        "evals": [{"id": i + 1, "prompt": p, "expected_output": "x"} for i, p in enumerate(prompts)]}),
        encoding="utf-8")
    return skill_dir


def _codes(skill_dir):
    return [f for f in review_skill_dir(skill_dir).findings if f.code == "evals-name-skill"]


def test_a_set_whose_prompts_all_name_the_skill_is_flagged_with_the_count(tmp_path):
    [finding] = _codes(_skill(tmp_path, NAMED))
    assert finding.level == "warn"
    assert finding.message.startswith("4 of 4 eval prompts")
    assert finding.path == "evals/evals.json"


def test_a_set_mostly_naming_the_skill_is_flagged_and_one_mostly_implicit_is_not(tmp_path):
    [finding] = _codes(_skill(tmp_path / "a", NAMED + PLAIN))
    assert finding.message.startswith("4 of 5 eval prompts")
    assert _codes(_skill(tmp_path / "b", NAMED[:1] + PLAIN * 2)) == []


def test_a_skill_without_evals_or_with_implicit_evals_has_no_finding(tmp_path):
    assert _codes(_skill(tmp_path / "a", PLAIN)) == []
    skill_dir = _skill(tmp_path / "b", NAMED)
    (skill_dir / "evals" / "evals.json").unlink()
    assert _codes(skill_dir) == []


def test_the_name_must_be_a_whole_word():
    assert not names_skill("run git-lfs pull", "git")
    assert names_skill("Use $git to rebase", "git")


@pytest.mark.parametrize("prompt, expected", [
    (NAMED[0], "Fix the link error in my build"),
    (NAMED[1], "Find why the kernel fails at runtime"),
    (NAMED[2], "Explain the undefined reference"),
    (NAMED[3], "Fix the device compile error."),
])
def test_strip_removes_the_name_and_its_lead_in(prompt, expected):
    assert strip_skill_name(prompt, "sycl-build-debug") == expected


def test_derive_writes_implicit_queries_labelled_with_their_skill(tmp_path, capsys):
    skill_dir = _skill(tmp_path, NAMED + PLAIN)
    out = tmp_path / "set.json"
    args = build_parser().parse_args(["eval", "triggers", "derive", str(skill_dir), "--out", str(out)])
    args.func(args)
    queries = json.loads(out.read_text(encoding="utf-8"))["queries"]
    assert [q["text"] for q in queries] == [
        "Fix the link error in my build", "Find why the kernel fails at runtime",
        "Explain the undefined reference", "Fix the device compile error.", PLAIN[0]]
    assert {q["expected_skill"] for q in queries} == {"sycl-build-debug"}
    assert not any(names_skill(q["text"], "sycl-build-debug") for q in queries)
    summary = json.loads(capsys.readouterr().out.split("\nwrote")[0])
    assert summary == {"n": 5, "stripped": 4, "still_named": 0}


def test_derive_refuses_a_file_that_is_not_an_evals_json(tmp_path):
    bad = tmp_path / "x.json"
    bad.write_text("[]", encoding="utf-8")
    args = build_parser().parse_args(["eval", "triggers", "derive", str(bad), "--out", str(tmp_path / "o.json")])
    with pytest.raises(InputError, match="not a skill-creator evals.json"):
        args.func(args)



def _write_evals(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_read_eval_set_needs_an_evals_list_takes_skill_name_and_skips_blank_prompts(tmp_path):
    with pytest.raises(ValueError, match="no `evals` list"):
        read_eval_set(_write_evals(tmp_path / "a.json", {"skill_name": "x", "evals": "nope"}))
    evals = read_eval_set(_write_evals(tmp_path / "flat" / "e.json", {
        "skill_name": " my-skill ", "evals": [{"id": 1, "prompt": "  "}, {"id": 2, "prompt": "go"}]}))
    assert evals.skill == "my-skill"
    assert evals.prompts == [("2", "go")]


def test_an_empty_eval_set_has_no_finding(tmp_path):
    skill_dir = _skill(tmp_path, [])
    assert _codes(skill_dir) == []


def _derive(tmp_path, capsys, *sources, fmt="reach"):
    out = tmp_path / "set.json"
    args = build_parser().parse_args(["eval", "triggers", "derive", *map(str, sources), "--out", str(out),
                                      "--format", fmt])
    args.func(args)
    data = json.loads(out.read_text(encoding="utf-8"))
    return data["queries" if fmt == "reach" else "questions"], capsys.readouterr().out


def test_derive_keeps_the_original_only_for_stripped_prompts_and_prints_an_indented_summary(tmp_path, capsys):
    queries, out = _derive(tmp_path, capsys, _skill(tmp_path, NAMED[:1] + PLAIN), fmt="questions")
    assert queries[0]["source_text"] == NAMED[0]
    assert "source_text" not in queries[1]
    assert out.startswith('{\n  "n": 2,\n  "stripped": 1,\n  "still_named": 0\n}\n')
    assert "warning" not in out


def test_derive_counts_and_warns_about_queries_that_still_name_the_skill(tmp_path, capsys):
    skill_dir = _skill(tmp_path, ["Explain sycl-build-$sycl-build-debug debug output"])
    queries, out = _derive(tmp_path, capsys, skill_dir)
    assert queries[0]["text"] == "Explain sycl-build- debug output"  # the removal joins a new mention
    assert json.loads(out.split("\nwarning")[0])["still_named"] == 1
    assert "warning: 1 derived queries still name their skill" in out


def test_derive_refuses_the_same_query_id_from_two_eval_sets(tmp_path, capsys):
    skill_dir = _skill(tmp_path, PLAIN)
    with pytest.raises(InputError, match="duplicate query id across --evals: sycl-build-debug-1"):
        _derive(tmp_path, capsys, skill_dir, skill_dir / "evals" / "evals.json")
