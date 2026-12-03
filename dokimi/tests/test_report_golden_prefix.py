# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A golden set whose id prefix has a hyphen is reported as golden, not as generated questions."""

import json

import pytest

from dokimi.records import records
from dokimi.report.eval_report import detect_static_prefix, generate_report
from dokimi.report.single_condition_report import write_eval_report


def _pair(qid: str, with_docs: float, without_docs: float) -> dict:
    return {"question_id": qid, "question_text": f"question {qid}", "difficulty": "easy",
            "with_docs": {"aggregate": with_docs}, "without_docs": {"aggregate": without_docs},
            "delta": with_docs - without_docs}


def _row(lines: list[str], label: str) -> tuple[int, float, float, float]:
    """The count, both means and the delta of the summary row named `label`, read cell by cell."""
    cells = [c.strip().strip("*") for c in next(ln for ln in lines if ln.startswith(f"| {label} |")).strip("|").split("|")]
    return int(cells[1]), float(cells[2]), float(cells[3]), float(cells[4])


def _evaluations(prefix: str) -> list[dict]:
    return ([_pair(f"{prefix}{i:03d}", 80.0, 60.0) for i in (1, 2, 3)]
            + [_pair(f"gen-{i}", 50.0, 50.0) for i in (1, 2, 3)])


@pytest.mark.parametrize("prefix", ["onetbb-Q", "intel-performance-skills-Q"])
def test_report_eval_splits_golden_from_generated_for_a_prefix_with_or_without_a_hyphen(tmp_path, prefix):
    path = tmp_path / "eval" / "lib.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"evaluations": _evaluations(prefix)}), encoding="utf-8")
    md = tmp_path / "lib.md"
    qa = tmp_path / "lib.qa.json"
    generate_report(str(path), str(md), str(qa))

    lines = md.read_text(encoding="utf-8").splitlines()
    assert _row(lines, "Golden (static)") == (3, 80.0, 60.0, 20.0)
    assert _row(lines, "Generated (dynamic)") == (3, 50.0, 50.0, 0.0)
    sources = {r["question_id"]: r["source"] for r in json.loads(qa.read_text(encoding="utf-8"))["records"]}
    assert sources == {f"{prefix}001": "static", f"{prefix}002": "static", f"{prefix}003": "static",
                       "gen-1": "dynamic", "gen-2": "dynamic", "gen-3": "dynamic"}


def test_the_one_condition_page_marks_a_hyphenated_golden_set_static(tmp_path):
    items = [{"question_id": qid, "question_text": f"question {qid}", "difficulty": "easy",
              "with_docs": None, "without_docs": {"aggregate": 70.0}}
             for qid in ("intel-performance-skills-Q001", "gen-1")]
    path = tmp_path / "eval" / "lib.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"run_metadata": {"run_intent": "knowledge"}, "evaluations": items}),
                    encoding="utf-8")
    qa = tmp_path / "lib.qa.json"
    write_eval_report(str(path), str(tmp_path / "lib.md"), str(qa))
    sources = {r["question_id"]: r["source"] for r in json.loads(qa.read_text(encoding="utf-8"))["records"]}
    assert sources == {"intel-performance-skills-Q001": "static", "gen-1": "dynamic"}


@pytest.mark.parametrize("qid, expected", [
    ("onetbb-Q001", "onetbb-Q"),
    ("intel-performance-skills-Q001", "intel-performance-skills-Q"),
    ("gen-1", None),
    ("intel-performance-skills-Qx", None),
    ("intel-performance-skills-Q", None),
])
def test_detect_static_prefix_takes_everything_before_the_q_and_digits(qid, expected):
    evals = records([_pair(qid, 80.0, 60.0)], kind="evaluations")
    assert detect_static_prefix(evals) == expected
