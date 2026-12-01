# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Which questions model-compare counts as common to every run."""

from dokimi.report.model_compare import _common_scores


def _common(rows_a, rows_b):
    return _common_scores({"a": rows_a, "b": rows_b}, ["a", "b"])[0]


def test_common_questions_need_the_same_text_for_an_id():
    """#1308: an id reused for a different question is not a common question."""
    a = [{"question_id": "shared", "question_text": "one"}, {"question_id": "q1", "question_text": "create"}]
    b = [{"question_id": "shared", "question_text": "one"}, {"question_id": "q1", "question_text": "cancel"}]
    assert _common(a, b) == {"shared"}


def test_common_questions_skip_the_text_check_without_text():
    """#1308: a row with no question text still matches by id."""
    a = [{"question_id": "q1", "question_text": "create"}, {"question_id": "q2"}]
    b = [{"question_id": "q1", "question_text": ""}, {"question_id": "q2", "question_text": "x"}]
    assert _common(a, b) == {"q1", "q2"}


def test_pooled_replicates_drop_an_id_with_different_text():
    """#1308: with --pool-replicates, replicates that disagree on an id's text do not pool."""
    from dokimi.report.model_compare import generate_section_report

    def run(text):
        return {"model": "m", "baseline_arm": "baseline", "arms": ["baseline", "docs"], "answers": [],
                "evaluations": [{"question_id": "q1", "question_text": text,
                                 "scores": {"baseline": {"aggregate": 60}, "docs": {"aggregate": 80}}}]}
    out = "\n".join(generate_section_report([("a", run("create")), ("b", run("cancel"))], ["a", "b"],
                                            "Regular", pool_replicates=True))
    assert "Common questions evaluated: **0**" in out
    assert "or having different text" in out


def test_common_questions_many_ids_with_agreeing_text_stay_fast():
    """#1308: the text check is linear: the number of id comparisons grows with the input, not its square."""
    calls = [0]

    class CountedId(str):
        __hash__ = str.__hash__

        def __eq__(self, other):
            calls[0] += 1
            return str.__eq__(self, other)

    n = 300
    rows = [{"question_id": CountedId(f"q{i}"), "question_text": f"t{i}"} for i in range(n)]
    assert len(_common(rows, [dict(r) for r in rows])) == n
    assert calls[0] < 20 * n


def test_pooling_keeps_the_text_a_later_replicate_recorded():
    """#1308: a replicate without text does not hide the text of another replicate."""
    from dokimi.report.model_compare import generate_section_report

    def run(model, text):
        ev = {"question_id": "q1", "scores": {"baseline": {"aggregate": 60}, "docs": {"aggregate": 80}}}
        if text:
            ev["question_text"] = text
        return {"model": model, "baseline_arm": "baseline", "arms": ["baseline", "docs"], "answers": [],
                "evaluations": [ev]}
    runs = [("a1", run("A", "")), ("a2", run("A", "create")), ("b", run("B", "cancel"))]
    out = "\n".join(generate_section_report(runs, ["a1", "a2", "b"], "Regular", pool_replicates=True))
    assert "Common questions evaluated: **0**" in out
