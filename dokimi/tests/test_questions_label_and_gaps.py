# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""What a generated question set can and cannot be checked for: a product label taken for a package by the
generator, a leak check with no grading to compare, and a skill arm level with the no-skill arm below the ceiling.
No model is called."""

from __future__ import annotations

import json
from unittest.mock import Mock, patch

import pytest

from dokimi import cli
from dokimi.commands.questions import label_overuse_warning
from dokimi.eval.headroom import CEILING, format_table, headroom
from dokimi.eval.leakgate import format_table as leak_table, run as leak_run
from tests.headroom_fixtures import _run

PERSONAS = {"personas": [{"id": "p1", "name": "dev", "skill_level": "beginner"}]}
LABEL = "optimization-zone-pyml"
LABEL_HEAVY = [f"How do I install {LABEL} for case {i}?" for i in range(3)] + ["What does numpy.dot do?"]


# --- the product label read as a package ------------------------------------------------------

def test_a_label_in_most_questions_that_the_docs_never_name_is_warned_about():
    warning = label_overuse_warning(LABEL, [{"question": q} for q in LABEL_HEAVY], subject=LABEL,
                                    doc_text="numpy and scikit-learn on xeon")
    assert warning and "3 of 4" in warning and "--product-description" in warning


def test_a_label_the_docs_name_is_not_warned_about():
    assert label_overuse_warning("oneTBB", [{"question": "How does oneTBB split a range?"}], subject="oneTBB",
                                 doc_text="onetbb parallel_for splits a range") is None


def test_a_label_in_a_quarter_of_the_questions_or_fewer_is_not_warned_about():
    qs = [{"question": f"q{i}"} for i in range(3)] + [{"question": f"install {LABEL}?"}]
    assert label_overuse_warning(LABEL, qs, subject=LABEL, doc_text="numpy") is None


def test_with_no_local_docs_nothing_is_warned_about():
    assert label_overuse_warning(LABEL, [{"question": q} for q in LABEL_HEAVY], subject=LABEL, doc_text=None) is None


def _generate(tmp_path, monkeypatch, reply, *extra):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "numpy.md").write_text("# NumPy on Xeon\nnumpy.dot uses oneMKL.\n", encoding="utf-8")
    (tmp_path / "personas.json").write_text(json.dumps(PERSONAS), encoding="utf-8")
    (tmp_path / "topics.json").write_text('["dot products"]', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("dokimi.commands._shared.load_runtime_config", dict)
    llm = Mock(invoke=Mock(return_value=Mock(content=json.dumps(reply))))
    monkeypatch.setattr("sys.argv", [
        "dokimi", "eval", "questions", "generate", "--product", LABEL, "--personas", "personas.json",
        "--topics", "topics.json", "--doc-source", f"local:{docs}", "--out", "q.json", *extra])
    with patch("dokimi.questions.llm_gen.Invoker", Mock(return_value=llm)):
        cli.main()
    prompt = llm.invoke.call_args[0][0]
    return prompt if isinstance(prompt, str) else json.dumps(prompt, default=str)


def test_generate_warns_when_the_label_is_taken_for_a_package_and_says_leak_needs_grading(tmp_path, monkeypatch,
                                                                                          capsys):
    _generate(tmp_path, monkeypatch, LABEL_HEAVY)
    captured = capsys.readouterr()
    assert f"warning: 3 of 4 questions name '{LABEL}'" in captured.err
    assert "`eval import`" in captured.out
    assert json.loads((tmp_path / "q.json").read_text())["product"] == LABEL


def test_a_product_description_is_the_subject_of_the_prompt_and_the_label_stays_the_set_product(
        tmp_path, monkeypatch, capsys):
    prompt = _generate(tmp_path, monkeypatch, ["What does numpy.dot do on Xeon?"],
                       "--product-description", "NumPy and scikit-learn on Intel Xeon")
    assert "NumPy and scikit-learn on Intel Xeon" in prompt and LABEL not in prompt
    assert "warning:" not in capsys.readouterr().err
    assert json.loads((tmp_path / "q.json").read_text())["product"] == LABEL


# --- leak on a set with no grading ----------------------------------------------------------------

def test_leak_on_ungraded_questions_names_the_missing_import_step():
    questions = [{"id": "1", "question": "How?"}, {"id": "2", "question": "Why?"}]
    result = leak_run({"SKILL.md": "---\nname: d\n---\nbody\n"}, questions)
    assert result["status"] == "inconclusive" and result["summary"]["unchecked"] == 2
    table = leak_table(result)
    assert "2 of 2 items have no grading block" in table and "`eval import`" in table


def test_leak_with_grading_does_not_print_the_import_hint():
    questions = [{"id": "1", "question": "How?", "grading": {"checks": [
        {"type": "match", "values": ["a long expected answer of many plain words here"], "location": "any"}]}}]
    assert "eval import" not in leak_table(leak_run({"SKILL.md": "unrelated text"}, questions))


# --- headroom: a skill arm level with the no-skill arm ------------------------------------------

def _reps(baseline, docs, n=3):
    return [_run([("1", {"baseline": baseline, "docs": docs})]) for _ in range(n)]


def test_a_docs_arm_level_with_the_baseline_below_the_ceiling_is_no_gap():
    result = headroom(_reps(80, 80))
    (item,) = result["items"]
    assert (item["flag"], item["no_gap"]) == (None, True)
    assert result["summary"]["no_gap"] == 1
    table = format_table(result)
    assert "no_gap" in table and "(1 of them no gap)" in table


def test_a_docs_arm_that_beats_the_baseline_by_the_gap_has_headroom():
    result = headroom(_reps(80, 85))
    assert result["items"][0]["no_gap"] is False and result["summary"]["no_gap"] == 0


def test_min_gap_zero_turns_the_rule_off():
    assert headroom(_reps(80, 80), min_gap=0)["items"][0]["no_gap"] is False


def test_a_ceiling_item_is_not_also_no_gap():
    item = headroom(_reps(95, 95))["items"][0]
    assert (item["flag"], item["no_gap"]) == (CEILING, False)


@pytest.mark.parametrize("gap", [-0.1, 1.0])
def test_a_gap_outside_zero_to_one_is_refused(gap):
    with pytest.raises(ValueError, match="min_gap"):
        headroom(_reps(80, 80), min_gap=gap)


def test_the_headroom_command_takes_min_gap(tmp_path, monkeypatch, capsys):
    paths = []
    for i, docs in enumerate((80, 81, 79)):
        p = tmp_path / f"r{i}.json"
        p.write_text(json.dumps({"baseline_arm": "baseline",
                                 "answers": [{"question_id": "1", "question_text": "q",
                                              "arms": {"baseline": {"answer": "x"}, "docs": {"answer": f"y{i}"}}}],
                                 "evaluations": [{"question_id": "1", "scores": {"baseline": {"aggregate": 80},
                                                                                 "docs": {"aggregate": docs}}}]}),
                     encoding="utf-8")
        paths.append(str(p))
    out = tmp_path / "h.json"
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "headroom", *paths, "--min-gap", "0.1", "--out", str(out)])
    cli.main()
    saved = json.loads(out.read_text())
    assert saved["thresholds"]["min_gap"] == 0.1 and saved["items"][0]["no_gap"] is True


# --- the local doc text the label is looked up in ------------------------------------------------

def test_local_doc_text_reads_the_files_the_generator_reads_lower_cased(tmp_path):
    from dokimi.commands.questions import _local_doc_text

    for name in ("a.md", "c.rst", "d.txt", "e.html", "f.htm", "h.py"):
        (tmp_path / name).write_text(f"Text-{name}", encoding="utf-8")
    text = _local_doc_text(f"local:{tmp_path}")
    for name in ("a.md", "c.rst", "d.txt", "e.html", "f.htm"):
        assert f"text-{name}" in text
    assert "h.py" not in text and "Text-" not in text


def test_local_doc_text_skips_a_fifo_instead_of_hanging(tmp_path):
    import os
    from dokimi.commands.questions import _local_doc_text

    (tmp_path / "a.md").write_text("Alpha", encoding="utf-8")
    os.mkfifo(tmp_path / "b.md")
    assert _local_doc_text(f"local:{tmp_path}") == "alpha"


def test_local_doc_text_skips_a_file_the_generator_skips_for_size(tmp_path):
    from dokimi.commands.questions import _local_doc_text

    (tmp_path / "a.md").write_text("Alpha", encoding="utf-8")
    (tmp_path / "big.md").write_text("x" * (513 * 1024), encoding="utf-8")
    assert _local_doc_text(f"local:{tmp_path}") == "alpha"


def test_local_doc_text_is_none_when_nothing_was_read(tmp_path):
    from dokimi.commands.questions import _local_doc_text

    (tmp_path / "script.py").write_text("x", encoding="utf-8")
    assert _local_doc_text(f"local:{tmp_path}") is None
    assert _local_doc_text(f"local:{tmp_path / 'missing'}") is None


def test_local_doc_text_is_none_when_a_file_cannot_be_read(tmp_path):
    import os
    from dokimi.commands.questions import _local_doc_text

    (tmp_path / "a.md").write_text("Alpha", encoding="utf-8")
    bad = tmp_path / "b.md"
    bad.write_text("Beta", encoding="utf-8")
    bad.chmod(0)
    try:
        if os.access(bad, os.R_OK):
            pytest.skip("files are readable whatever their mode (root)")
        assert _local_doc_text(f"local:{tmp_path}") is None
    finally:
        bad.chmod(0o644)


def test_local_doc_text_of_one_file_reads_that_file_whatever_its_suffix(tmp_path):
    from dokimi.commands.questions import _local_doc_text

    one = tmp_path / "notes.py"
    one.write_text("ONE file", encoding="utf-8")
    assert _local_doc_text(f"local:{one}") == "one file"


@pytest.mark.parametrize("source", [None, "", "context7:/numpy/numpy", "https://example.com/docs"])
def test_local_doc_text_of_a_source_that_is_not_local_is_none(source, tmp_path, monkeypatch):
    from dokimi.commands.questions import _local_doc_text

    monkeypatch.chdir(tmp_path)
    assert _local_doc_text(source) is None


def test_local_doc_text_is_none_when_the_files_are_past_the_cap(tmp_path, monkeypatch):
    from dokimi.commands import questions

    monkeypatch.setattr(questions, "_DOC_TEXT_CAP", 10)
    for name in ("a", "b", "c"):
        (tmp_path / f"{name}.md").write_text(name * 10, encoding="utf-8")
    (tmp_path / "c.md").write_text("zzlabel", encoding="utf-8")
    assert questions._local_doc_text(f"local:{tmp_path}") is None
    assert label_overuse_warning(LABEL, [{"question": LABEL}] * 3, subject=LABEL,
                                 doc_text=questions._local_doc_text(f"local:{tmp_path}")) is None


def test_the_docs_are_not_read_while_the_label_share_is_low():
    calls = []
    qs = [{"question": f"q{i}"} for i in range(4)]
    assert label_overuse_warning(LABEL, qs, subject=LABEL, doc_text=lambda: calls.append(1)) is None
    assert calls == []


def test_a_description_changes_the_topic_cache_directory(tmp_path, monkeypatch):
    seen = []

    class Extractor:
        def __init__(self, mcp_client, cache_dir):
            seen.append(cache_dir)

        def extract_topics(self, **kw):
            seen.append(kw["library_name"])
            raise SystemExit(0)

    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text("x", encoding="utf-8")
    (tmp_path / "personas.json").write_text(json.dumps(PERSONAS), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("dokimi.commands._shared.load_runtime_config", dict)
    monkeypatch.setattr("dokimi.questions.RagasSeedExtractor", Extractor)
    for extra in ((), ("--product-description", "NumPy on Xeon"), ("--product-description", "SciPy on Xeon")):
        monkeypatch.setattr("sys.argv", [
            "dokimi", "eval", "questions", "generate", "--product", LABEL, "--personas", "personas.json",
            "--doc-source", f"local:{docs}", "--out", "q.json", *extra])
        with pytest.raises(SystemExit):
            cli.main()
    dirs = seen[0::2]
    assert len(set(dirs)) == 3


def test_plain_string_questions_are_counted():
    assert "3 of 4" in label_overuse_warning(LABEL, LABEL_HEAVY, subject=LABEL, doc_text="numpy")


def test_the_label_in_a_field_other_than_the_question_is_not_counted():
    qs = [{"question": "What does numpy.dot do?", "persona": LABEL} for _ in range(4)]
    assert label_overuse_warning(LABEL, qs, subject=LABEL, doc_text="numpy") is None


def test_with_a_product_description_the_warning_does_not_suggest_one():
    warning = label_overuse_warning(LABEL, LABEL_HEAVY, subject="NumPy on Xeon", doc_text="numpy")
    assert warning == (f"3 of 4 questions name {LABEL!r}, which the docs never mention: the generator took the "
                       "label for a real package")


# --- the leak hint counts only items with no grading at all ----------------------------------------

def test_an_item_graded_too_short_to_compare_is_not_counted_as_ungraded():
    questions = [{"id": "1", "question": "How?"},
                 {"id": "2", "question": "Why?", "grading": {"checks": [
                     {"type": "match", "values": ["short"], "location": "any"}]}}]
    result = leak_run({"SKILL.md": "body"}, questions)
    assert [r["status"] for r in result["items"]] == ["unchecked", "unchecked"]
    assert "1 of 2 items have no grading block" in leak_table(result)


def test_an_item_with_only_regex_checks_is_graded_not_counted_as_ungraded():
    questions = [{"id": "1", "question": "How?"},
                 {"id": "2", "question": "Why?", "grading": {"checks": [{"type": "regex", "values": ["a.*b"]}]}},
                 {"id": "3", "question": "When?", "grading": {"checks": [
                     {"type": "match", "values": ["something long enough to compare here"], "negate": True}]}}]
    table = leak_table(leak_run({"SKILL.md": "body"}, questions))
    assert "1 of 3 items have no grading block" in table


# --- the headroom table ----------------------------------------------------------------------------

def _row(table, qid="1"):
    return next(line.split() for line in table.splitlines() if line.split()[:1] == [qid])


def test_a_no_gap_item_gets_its_own_row_and_the_note_names_the_gap():
    table = format_table(headroom(_reps(80, 80)))
    assert _row(table)[-2:] == ["no_gap", "no"]
    assert "note: no_gap: no arm beats the no-skill arm by 0.05 on these items" in table


def test_a_flagged_item_shows_its_flag_not_no_gap():
    assert _row(format_table(headroom(_reps(95, 95))))[-2:] == [CEILING, "no"]


def test_a_result_written_before_the_gap_rule_reads_as_no_gap_zero():
    result = headroom(_reps(80, 80))
    for item in result["items"]:
        del item["no_gap"]
    del result["thresholds"]["min_gap"]
    del result["summary"]["no_gap"]
    table = format_table(result)
    assert "(no item is flagged or provisional)" in table
    assert "no gap below 0 over no-skill" in table and "of them no gap" not in table
    assert "note: no_gap" not in table


def test_a_no_gap_note_without_a_recorded_gap_says_zero():
    result = headroom(_reps(80, 80))
    del result["thresholds"]["min_gap"]
    assert "no arm beats the no-skill arm by 0 on these items" in format_table(result)


def test_min_gap_zero_is_off_even_where_the_skill_arm_scores_below_the_no_skill_arm():
    assert headroom(_reps(80, 70), min_gap=0)["items"][0]["no_gap"] is False


def test_a_no_gap_item_is_a_subset_of_the_unflagged_count_in_the_summary_line():
    table = format_table(headroom(_reps(80, 80)))
    assert "unflagged 1 (1 of them no gap)" in table and "no gap 1," not in table


def test_a_regression_is_not_described_as_no_difference():
    table = format_table(headroom(_reps(80, 10)))
    assert "no arm improved by the required margin" in table and "no measured difference" not in table
