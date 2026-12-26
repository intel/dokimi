# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The arms Summary prints each treatment arm's mean over the questions its delta is over (#1584)."""

import json
import re
from types import SimpleNamespace

import pytest

from dokimi import cli, llm
from dokimi.eval.arm_runner import ArmRunner
from dokimi.report.arms_pairs import pairs_note, shown_mean
from dokimi.report.arms_report import render_arms_report

NOTE_START = "_A treatment arm with a delta shows the Avg and n"


def _runner(*arms):
    runner = ArmRunner.__new__(ArmRunner)
    runner.treatments = [SimpleNamespace(name=a) for a in ("baseline", *arms)]
    runner.turn_reminder = None
    runner.stats_correction = "holm"
    return runner


def _row(qid, **scores):
    return {"question_id": qid, "question_text": f"Q{qid}",
            "scores": {arm: ({"aggregate": s} if isinstance(s, (int, float)) else {"error": s})
                       for arm, s in scores.items()}}


def _issue_rows(*arms):
    """The issue's four questions: the baseline reply to the first one came back empty."""
    docs = [80, 90, 85, 95]
    base = ["empty_reply", 30, 38, 52]
    return [_row(str(i), baseline=base[i], docs=docs[i], **{a: docs[i] - 5 for a in arms}) for i in range(4)]


def test_summarize_pairs_the_mean_beside_the_delta_and_keeps_the_unpaired_one():
    summary = _runner("docs")._summarize(_issue_rows(), "baseline")
    docs, base = summary["per_arm"]["docs"], summary["per_arm"]["baseline"]
    assert (docs["paired_avg_aggregate"], docs["paired_n"]) == (90.0, 3)
    assert (docs["avg_aggregate"], docs["n"]) == (87.5, 4)
    assert (base["avg_aggregate"], base["n"]) == (40.0, 3)
    assert docs["delta_vs_baseline"] == 50.0
    assert docs["paired_avg_aggregate"] - base["avg_aggregate"] == docs["delta_vs_baseline"]


def test_the_baseline_and_an_arm_without_a_pair_have_no_paired_fields():
    rows = [_row("1", baseline="empty_reply", docs=70, other="empty_reply"),
            _row("2", baseline=40, docs=90, other="empty_reply")]
    per_arm = _runner("docs", "other")._summarize(rows, "baseline")["per_arm"]
    assert not {"paired_avg_aggregate", "paired_n"} & per_arm["baseline"].keys()
    assert not {"paired_avg_aggregate", "paired_n"} & per_arm["other"].keys()
    assert per_arm["other"]["delta_vs_baseline"] is None
    assert (per_arm["docs"]["paired_avg_aggregate"], per_arm["docs"]["paired_n"]) == (90.0, 1)


def test_each_treatment_arm_is_paired_with_the_baseline_on_its_own_questions():
    rows = _issue_rows("other")
    rows.append(_row("4", baseline=60, docs=80, other="empty_reply"))
    rows[1]["scores"]["other"] = {"error": "empty_reply"}
    summary = _runner("docs", "other")._summarize(rows, "baseline")["per_arm"]
    assert (summary["docs"]["paired_avg_aggregate"], summary["docs"]["paired_n"]) == (87.5, 4)
    assert (summary["other"]["paired_avg_aggregate"], summary["other"]["paired_n"]) == (85.0, 2)
    assert summary["baseline"]["n"] == 4


def _artifact(per_arm, arms=("baseline", "docs")):
    return {"library_name": "Z", "arms": list(arms), "baseline_arm": "baseline",
            "summary": {"per_arm": per_arm}}


def _table_rows(md):
    """The rows of the Summary table: the lines before the significance table's heading."""
    return [ln for ln in md.split("\n## ")[1].splitlines() if ln.startswith("| `")]


def test_the_markdown_table_shows_the_pair_mean_and_count_and_no_note_when_the_counts_agree():
    per_arm = _runner("docs")._summarize(_issue_rows(), "baseline")["per_arm"]
    md = render_arms_report(_artifact(per_arm))
    assert _table_rows(md) == ["| `baseline` | 40.0 | (baseline) | 3 | 1 |", "| `docs` | 90.0 | +50.0 | 3 | 0 |"]
    assert NOTE_START not in md
    assert pairs_note(per_arm, "baseline") is None


def test_the_note_names_the_rows_when_a_pair_count_differs_from_the_baseline_n():
    rows = _issue_rows("other")
    rows[2]["scores"]["other"] = {"error": "empty_reply"}
    per_arm = _runner("docs", "other")._summarize(rows, "baseline")["per_arm"]
    md = render_arms_report(_artifact(per_arm, ("baseline", "docs", "other")))
    assert _table_rows(md)[2].startswith("| `other` | ") and "| 2 | 1 |" in _table_rows(md)[2]
    [note] = [ln for ln in md.splitlines() if ln.startswith(NOTE_START)]
    assert "the baseline row and an arm with no delta show every question each scored._" in note
    assert pairs_note(per_arm, "baseline") == note


def test_the_note_says_an_arm_with_no_pair_shows_its_own_questions():
    rows = [_row("1", baseline=40, docs=90), _row("2", baseline=60), _row("3", other=80)]
    per_arm = _runner("docs", "other")._summarize(rows, "baseline")["per_arm"]
    md = render_arms_report(_artifact(per_arm, ("baseline", "docs", "other")))
    assert per_arm["other"]["delta_vs_baseline"] is None
    assert _table_rows(md)[2].startswith("| `other` | 80.0 | ") and "| 1 |" in _table_rows(md)[2]
    [note] = [ln for ln in md.splitlines() if ln.startswith(NOTE_START)]
    assert "an arm with no delta show every question each scored" in note


def test_a_summary_without_paired_fields_prints_as_before():
    per_arm = {"baseline": {"avg_aggregate": 40.0, "n": 3, "errors": 1, "delta_vs_baseline": None},
               "docs": {"avg_aggregate": 87.5, "n": 4, "errors": 0, "delta_vs_baseline": 50.0}}
    md = render_arms_report(_artifact(per_arm))
    assert _table_rows(md) == ["| `baseline` | 40.0 | (baseline) | 3 | 1 |", "| `docs` | 87.5 | +50.0 | 4 | 0 |"]
    assert NOTE_START not in md
    assert shown_mean("docs", per_arm["docs"], "baseline") == (87.5, 4)


def test_the_baseline_row_keeps_its_own_mean_even_if_it_carries_paired_fields():
    stats = {"avg_aggregate": 40.0, "n": 3, "paired_avg_aggregate": 10.0, "paired_n": 1}
    assert shown_mean("baseline", stats, "baseline") == (40.0, 3)
    assert shown_mean("docs", stats, "baseline") == (10.0, 1)


def _run_issue_script(tmp_path, monkeypatch, capsys, docs_empty=None):
    """The issue's script: four questions, a fake model, one empty baseline reply (question q-Aster).

    ``docs_empty`` names a module whose docs-arm reply is empty too.
    """
    docs = tmp_path / "docs"
    docs.mkdir()
    mods = {"Aster": "ZQX-1037", "Birch": "ZQX-1074", "Cedar": "ZQX-1111", "Dahlia": "ZQX-1148"}
    for m, code in mods.items():
        (docs / f"{m}.md").write_text(f"# Module {m}\n\nThe activation code of module {m} is {code}.\n", encoding="utf-8")
    qs = [{"id": f"q-{m}", "text": f"What is the activation code of module {m}?", "difficulty": "easy"} for m in mods]
    (tmp_path / "q.json").write_text(json.dumps({"library": "Zentrix", "questions": qs}), encoding="utf-8")
    judge_scores = {"FOUND": [80, 90, 85, 95], "NOTFOUND": [30, 38, 35, 47]}

    def respond(request):
        text = "\n".join(str(m.get("content")) for m in request.messages)
        m = re.search(r"activation code of module (\w+)\?", text).group(1)
        if "evaluating the quality of an answer" in text:
            s = judge_scores["NOTFOUND" if "NOTFOUND" in text else "FOUND"][list(mods).index(m)]
            return json.dumps({k: s for k in ("correctness", "completeness", "specificity", "code_quality",
                                              "actionability", "aggregate")})
        if "# Module" not in text:
            return "" if m == "Aster" else f"NOTFOUND: I do not know the code of {m}."
        return "" if m == docs_empty else f"FOUND: the code of {m} is {mods[m]}."

    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-a-real-key")
    monkeypatch.setattr("sys.argv", [
        "dokimi", "arms", "run", "--product", "Zentrix", "--questions", str(tmp_path / "q.json"),
        "--arm", f"baseline,docs:local:{docs}", "--model", "openai/answer-m", "--judge",
        "--judge-model", "judge-m", "--judge-provider", "openai", "--concurrency", "1",
        "--out", str(tmp_path / "arms.json"), "--out-md", str(tmp_path / "arms.md")])
    code = None
    with llm.use_adapter(llm.FakeAdapter(respond=respond)):
        try:
            cli.main()
        except SystemExit as exc:
            code = exc.code
    assert code == 1  # the empty reply is a lost call: the files are saved, then the run exits 1
    return capsys.readouterr().out, (tmp_path / "arms.md").read_text(encoding="utf-8")


@pytest.mark.timeout(120)
def test_arms_run_prints_the_pair_means_in_the_console_and_the_report(tmp_path, monkeypatch, capsys):
    out, md = _run_issue_script(tmp_path, monkeypatch, capsys)
    summary = out.split("Summary (avg aggregate):")[1].splitlines()
    assert [ln.split() for ln in summary[1:3]] == [["baseline", "40.0", "(1", "errors)"],
                                                  ["docs", "90.0", "(delta", "+50.0)"]]
    assert _table_rows(md)[:2] == ["| `baseline` | 40.0 | (baseline) | 3 | 1 |", "| `docs` | 90.0 | +50.0 | 3 | 0 |"]
    artifact = json.loads((tmp_path / "arms.json").read_text(encoding="utf-8"))
    docs = artifact["summary"]["per_arm"]["docs"]
    assert (docs["avg_aggregate"], docs["n"], docs["paired_avg_aggregate"], docs["paired_n"]) == (87.5, 4, 90.0, 3)
    assert NOTE_START not in out and NOTE_START not in md


@pytest.mark.timeout(120)
def test_arms_run_prints_the_note_when_a_pair_count_differs_from_the_baseline_n(tmp_path, monkeypatch, capsys):
    out, md = _run_issue_script(tmp_path, monkeypatch, capsys, docs_empty="Dahlia")
    summary = out.split("Summary (avg aggregate):")[1].splitlines()
    assert summary[2].split() == ["docs", "87.5", "(delta", "+51.0)", "(1", "errors)"]
    assert _table_rows(md)[:2] == ["| `baseline` | 40.0 | (baseline) | 3 | 1 |", "| `docs` | 87.5 | +51.0 | 2 | 1 |"]
    assert summary[3].startswith(NOTE_START)
    assert sum(ln.startswith(NOTE_START) for ln in md.splitlines()) == 1
