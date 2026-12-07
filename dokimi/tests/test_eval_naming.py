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
    skill_dir = _skill(tmp_path, ["Explain sycl-build-`$sycl-build-debug`debug output"])
    queries, out = _derive(tmp_path, capsys, skill_dir)
    assert queries[0]["text"] == "Explain sycl-build-debug output"  # the removal joins a new mention
    assert json.loads(out.split("\nwarning")[0])["still_named"] == 1
    assert "warning: 1 derived queries still name their skill" in out


def test_derive_refuses_the_same_query_id_from_two_eval_sets(tmp_path, capsys):
    skill_dir = _skill(tmp_path, PLAIN)
    with pytest.raises(InputError, match="duplicate query id across --evals: sycl-build-debug-1"):
        _derive(tmp_path, capsys, skill_dir, skill_dir / "evals" / "evals.json")


@pytest.mark.parametrize("prompt, expected", [
    ("Can you use $sycl-build-debug to fix the link error?", "Can you fix the link error?"),
    ("I need to use $sycl-build-debug to debug", "I need to debug"),
    ("Run the sycl-build-debug skills on repo", "On repo"),
    ("Use $sycl-build-debug for the release notes", "The release notes"),
    ("Use `$sycl-build-debug` to fix the linker error.", "Fix the linker error."),
    ('Fix the link error using "$sycl-build-debug".', "Fix the link error."),
])
def test_strip_leaves_a_whole_request_for_connectors_quotes_and_plural_skills(prompt, expected):
    assert strip_skill_name(prompt, "sycl-build-debug") == expected


@pytest.mark.parametrize("prompt", ["Fill out the form in tax.pdf with my details",
                                    "Merge these two PDF files into one", "Use pdf to merge these"])
def test_a_bare_common_word_is_not_a_mention_and_is_left_alone(prompt):
    assert not names_skill(prompt, "pdf")
    assert strip_skill_name(prompt, "pdf") == prompt[:1].upper() + prompt[1:]


@pytest.mark.parametrize("name, prompt", [
    ("brand-guidelines", "Make this slide deck follow the brand guidelines"),
    ("frontend-design", "Improve the frontend design of my landing page"),
    ("webapp-testing", "Set up webapp testing for this Flask app"),
])
def test_a_spaced_phrase_is_not_a_mention_but_the_hyphenated_name_is(name, prompt):
    assert not names_skill(prompt, name)
    assert strip_skill_name(prompt, name) == prompt
    assert names_skill(f"Use {name} on this", name) and names_skill(f"Use the {name.replace('-', ' ')} skill", name)


@pytest.mark.parametrize("name", ["my-skill", "my_skill"])
def test_a_bare_underscore_or_hyphen_spelling_is_a_mention(name):
    assert names_skill("Use my_skill to fix the build", name)
    assert names_skill("Use my-skill to fix the build", name)
    assert strip_skill_name("Use my_skill to fix the build", name) == "Fix the build"
    assert not names_skill("Use my skill to fix the build", name)


def test_a_single_word_skill_is_named_by_a_sigil_or_the_word_skill():
    assert names_skill("Use $pdf to merge", "pdf") and names_skill("Use the pdf skill to merge", "pdf")
    assert strip_skill_name("Use the pdf skill to merge these", "pdf") == "Merge these"


def test_a_prompt_that_is_only_the_invocation_is_reported_not_dropped(tmp_path, capsys):
    skill_dir = _skill(tmp_path, ["Use $sycl-build-debug", "Fix my build"])
    queries, out = _derive(tmp_path, capsys, skill_dir)
    assert [q["text"] for q in queries] == ["Fix my build"]
    assert json.loads(out.split("\nwarning")[0])["dropped"] == ["sycl-build-debug-1"]
    assert "warning: 1 prompts were only the skill invocation" in out


@pytest.mark.parametrize("prompt", ["Use $sycl-build-debug!", "Use $sycl-build-debug?", "Use $sycl-build-debug?!"])
def test_a_prompt_left_with_only_punctuation_is_reported_not_written(prompt, tmp_path, capsys):
    assert strip_skill_name(prompt, "sycl-build-debug") == ""
    skill_dir = _skill(tmp_path, [prompt, "Fix my build"])
    queries, out = _derive(tmp_path, capsys, skill_dir)
    assert [q["text"] for q in queries] == ["Fix my build"]
    assert "warning: 1 prompts were only the skill invocation" in out


def test_catalog_check_skips_a_symlinked_evals_directory(tmp_path):
    skill_dir = _skill(tmp_path / "a", NAMED)
    outside = tmp_path / "outside"
    (skill_dir / "evals").rename(outside)
    (skill_dir / "evals").symlink_to(outside, target_is_directory=True)
    assert _codes(skill_dir) == []


def test_catalog_check_skips_a_symlinked_or_oversized_evals_file_and_a_hidden_skill(tmp_path):
    skill_dir = _skill(tmp_path / "a", NAMED)
    real = tmp_path / "real.json"
    (skill_dir / "evals" / "evals.json").rename(real)
    (skill_dir / "evals" / "evals.json").symlink_to(real)
    assert _codes(skill_dir) == []
    big = _skill(tmp_path / "b", NAMED)
    with (big / "evals" / "evals.json").open("a", encoding="utf-8") as fh:
        fh.write(" " * (1 << 20))
    assert _codes(big) == []
    hidden = _skill(tmp_path / "c", NAMED)
    skill_md = hidden / "SKILL.md"
    skill_md.write_text(skill_md.read_text(encoding="utf-8").replace(
        "---\n\n# B", "disable-model-invocation: true\n---\n\n# B"), encoding="utf-8")
    assert _codes(hidden) == []


@pytest.mark.parametrize("prompt", [
    "Do not use $sycl-build-debug for this; just fix the typo",
    "Fix it without using the sycl-build-debug skill",
    "Don't use $sycl-build-debug here",
    "First, run $sycl-build-debug on the log, then fix the error",
])
def test_an_invocation_that_cannot_be_stripped_cleanly_is_left_named(prompt, tmp_path, capsys):
    assert strip_skill_name(prompt, "sycl-build-debug") == prompt
    queries, out = _derive(tmp_path, capsys, _skill(tmp_path, [prompt]))
    assert queries[0]["text"] == prompt
    summary = json.loads(out.split("\nwarning")[0])
    assert (summary["stripped"], summary["still_named"]) == (0, 1)
    assert "source_text" not in queries[0]


@pytest.mark.parametrize("prompt, expected", [
    ("Fix the build. Use $sycl-build-debug.", "Fix the build."),
    ("Is the build broken? Use $sycl-build-debug.", "Is the build broken?"),
    ("Use $sycl-build-debug and then fix the build", "Fix the build"),
])
def test_strip_leaves_no_doubled_punctuation_or_dangling_then(prompt, expected):
    assert strip_skill_name(prompt, "sycl-build-debug") == expected


def test_strip_keeps_dot_dot_paths_inside_the_task():
    prompt = "Use $sycl-build-debug to run `cd ..` and inspect `../src`"
    assert strip_skill_name(prompt, "sycl-build-debug") == "Run `cd ..` and inspect `../src`"


def test_strip_keeps_a_git_revision_range_inside_the_task():
    prompt = "Use $sycl-build-debug to run `git log main.. --oneline`"
    assert strip_skill_name(prompt, "sycl-build-debug") == "Run `git log main.. --oneline`"
    assert strip_skill_name("Fix it. Use $sycl-build-debug. Then run `git diff a..b`",
                            "sycl-build-debug") == "Fix it. Then run `git diff a..b`"


@pytest.mark.parametrize("name, prompt", [
    ("pdf", "Open https://example.org/pdf and summarize it."),
    ("pdf", "Read docs/pdf and list the headings."),
    ("pdf", "Open ./pdf/readme.md and summarize it."),
    ("pdf", "Open /pdf/readme.md and summarize it."),
    ("my-skill", "Open https://example.org/my-skill and summarize it."),
    ("my-skill", "Read src/my-skill/run.py and explain it."),
    ("pdf", "Open https://example.org/pdf skill documentation."),
    ("pdf", 'Open "docs/pdf" skill notes and list them.'),
    ("my-skill", "Open docs/my-skill skill notes and list them."),
])
def test_a_path_or_url_is_not_a_mention_and_is_left_alone(name, prompt):
    assert not names_skill(prompt, name)
    assert strip_skill_name(prompt, name) == prompt


def test_a_slash_command_at_a_token_start_is_still_a_mention():
    assert strip_skill_name("Use /pdf to summarize the report", "pdf") == "Summarize the report"
    assert strip_skill_name("Run (/pdf) on the report, then open https://example.org/pdf", "pdf").endswith(
        "https://example.org/pdf")
