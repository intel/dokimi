# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2404: two records of one question id are refused, or named, by every reader that would keep one of them.

The rule is ``docs/benchmarking-and-comparison.md``, "Two rows with one question id".
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi import cli

PLANS = [[], ["--dry-run"], ["--max-usd", "1000"]]
BOTH = ("baseline", "skill")
SCORE = json.dumps({"reasoning": "r", **dict.fromkeys(
    ("correctness", "completeness", "specificity", "code_quality", "actionability", "aggregate"), 80)})


def _cli(monkeypatch, *argv: str) -> int:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    try:
        cli.main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def _write(name: str, doc: object) -> str:
    Path(name).write_text(json.dumps(doc), encoding="utf-8")
    return name


@pytest.fixture(autouse=True)
def _in_tmp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)


def _answers(*rows: tuple, outcome: str | None = None) -> str:
    """An answers file of ``(question_id, arms)`` rows; each answer differs from every other."""
    return _write("answers.json", {"answers": [
        {"question_id": qid, "question_text": "How?", **({"expected_outcome": outcome} if outcome else {}),
         "arms": {arm: {"answer": f"{arm} {i}"} for arm in arms}}
        for i, (qid, arms) in enumerate(rows)]})


#: (rows, the id the message names, the rows it names)
SHAPES = {
    "one string twice": ([("q1", BOTH), ("q1", BOTH)], "'q1'", "0, 1"),
    "an integer and its string": ([(1, BOTH), ("1", BOTH)], "'1'", "0, 1"),
    "rows apart": ([("q1", BOTH), ("q2", BOTH), ("q1", BOTH)], "'q1'", "0, 2"),
    "three rows": ([("q1", BOTH), ("q1", BOTH), ("q1", BOTH)], "'q1'", "0, 1, 2"),
}
READ = {
    "distinct ids": [("q1", BOTH), ("q2", BOTH)],
    "a string that reads as a float beside an integer": [(1, BOTH), ("1.0", BOTH)],
}
#: Rows of one id that hold different answers to keep: pairwise keys by arm but the baseline, the re-scoring judge by every arm.
DIFFERENT_ARMS = {"eval score pairwise": [("q1", BOTH), ("q1", ("baseline", "other"))],
                  "eval judge agreement": [("q1", BOTH), ("q1", ("other",))]}
PAID = {
    "eval score pairwise": (["eval", "score", "pairwise", "--judge", "openai/gpt-4o-mini", "--out", "out.json"], "A"),
    "eval judge agreement": (["eval", "judge", "agreement", "--judge", "openai/gpt-4o-mini", "--out", "out.json"], SCORE),
}


@pytest.mark.parametrize("plan", PLANS, ids=["run", "dry run", "capped"])
@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("command", PAID)
def test_two_answers_for_one_id_and_arm_are_refused_before_any_call(provider_calls, monkeypatch, capsys,
                                                                    command, shape, plan):
    """docs/benchmarking-and-comparison.md: exit 2 naming the flag, file, id and rows, before any call."""
    rows, named, at = SHAPES[shape]
    answers = _answers(*rows)
    assert _cli(monkeypatch, *PAID[command][0], "--answers", answers, *plan) == 2
    arm = "skill" if command == "eval score pairwise" else "baseline"
    assert (f"Error: --answers {answers}: question id {named} is repeated for arm '{arm}' in rows {at}; "
            "only one would be kept") in capsys.readouterr().err
    assert provider_calls.calls == []
    assert not Path("out.json").exists()


@pytest.mark.parametrize("command", PAID)
def test_a_float_id_beside_its_integer_is_refused_as_a_float(provider_calls, monkeypatch, capsys, command):
    """docs/benchmarking-and-comparison.md: a reader of arm answers rejects a float id before the repeat rule."""
    answers = _answers((1, BOTH), (1.0, BOTH))
    assert _cli(monkeypatch, *PAID[command][0], "--answers", answers) == 2
    assert "question_id must be a string or an integer, got 1.0" in capsys.readouterr().err
    assert provider_calls.calls == []


@pytest.mark.parametrize("shape", READ)
@pytest.mark.parametrize("command", PAID)
def test_rows_that_hide_nothing_are_judged(provider_calls, monkeypatch, command, shape):
    """docs/benchmarking-and-comparison.md: distinct ids and ``"1.0"`` beside ``1`` are different ids."""
    argv, reply = PAID[command]
    provider_calls.push(*[reply] * 8)
    assert _cli(monkeypatch, *argv, "--answers", _answers(*READ[shape])) == 0
    assert Path("out.json").exists()


@pytest.mark.parametrize("command", PAID)
def test_rows_of_one_id_over_different_arms_are_judged(provider_calls, monkeypatch, command):
    """docs/benchmarking-and-comparison.md: two rows of one id that answer different arms are read."""
    argv, reply = PAID[command]
    provider_calls.push(*[reply] * 8)
    assert _cli(monkeypatch, *argv, "--answers", _answers(*DIFFERENT_ARMS[command])) == 0
    assert len(provider_calls.calls) == (4 if command == "eval score pairwise" else 3)


@pytest.mark.parametrize(("command", "extra"), [("eval score pairwise", ("q1", ("skill",))),
                                                ("eval judge agreement", ("q1", ()))],
                         ids=["no baseline answer to compare with", "no answer to score"])
def test_a_repeated_row_the_command_would_not_judge_is_not_refused(provider_calls, monkeypatch, command, extra):
    """docs/benchmarking-and-comparison.md: rows the command would not judge hide nothing."""
    argv, reply = PAID[command]
    provider_calls.push(*[reply] * 4)
    assert _cli(monkeypatch, *argv, "--answers", _answers(("q1", BOTH), extra)) == 0


def _scored(*rows: tuple, name: str = "scored.json") -> str:
    """An arms file whose ``evaluations`` are ``(question_id, arms)`` rows; each score differs from every other."""
    return _write(name, {"answers": [{"question_id": "a1", "question_text": "How?",
                                      "arms": {a: {"answer": a} for a in BOTH}}],
                         "evaluations": [{"question_id": qid, "scores": {a: {"aggregate": 10 + i} for a in arms}}
                                         for i, (qid, arms) in enumerate(rows)]})


def _coverage(*rows: tuple, name: str = "checklist.json") -> str:
    """An ``eval score checklist`` report of ``(question_id, arms)`` questions."""
    return _write(name, {"questions": [{"question_id": qid, "arms": {a: {"coverage": i / 10} for a in arms}}
                                       for i, (qid, arms) in enumerate(rows)]})


AGREEMENT = ["eval", "judge", "agreement", "--out", "out.json"]


@pytest.mark.parametrize("plan", PLANS, ids=["run", "dry run", "capped"])
@pytest.mark.parametrize("shape", SHAPES)
def test_two_stored_scores_for_one_id_and_arm_are_refused(provider_calls, monkeypatch, capsys, shape, plan):
    """docs/benchmarking-and-comparison.md: stored scores refuse two rows of one id and arm, naming `--no-stored`."""
    rows, named, at = SHAPES[shape]
    answers = _scored(*rows)
    argv = [*AGREEMENT, "--answers", answers, "--judge", "openai/gpt-4o-mini", *plan]
    assert _cli(monkeypatch, *argv) == 2
    assert (f"Error: --answers {answers} evaluations: question id {named} is repeated for arm 'baseline' in rows {at}; "
            "only one would be kept. Pass --no-stored to compare without these scores.") in capsys.readouterr().err
    assert provider_calls.calls == []
    assert not Path("out.json").exists()


@pytest.mark.parametrize("shape", SHAPES)
def test_two_checklist_questions_for_one_id_and_arm_are_refused(provider_calls, monkeypatch, capsys, shape):
    """docs/benchmarking-and-comparison.md: `--checklist` refuses two questions of one id, in any of its files."""
    rows, named, at = SHAPES[shape]
    first = _coverage(("q1", BOTH), name="first.json")
    second = _coverage(*rows, name="second.json")
    assert _cli(monkeypatch, *AGREEMENT, "--answers", _answers(("q1", BOTH)), "--judge", "openai/gpt-4o-mini",
                "--checklist", first, "--checklist", second) == 2
    assert (f"Error: --checklist {second}: question id {named} is repeated for arm 'baseline' in rows {at}; "
            "only one would be kept") in capsys.readouterr().err
    assert provider_calls.calls == []


def test_a_whole_float_checklist_id_is_its_integer(monkeypatch, capsys):
    """docs/benchmarking-and-comparison.md: a whole-number float is compared as its integer."""
    path = _coverage((1, BOTH), (1.0, BOTH))
    assert _cli(monkeypatch, *AGREEMENT, "--answers", _answers(("q1", BOTH)), "--checklist", path) == 2
    assert "question id '1' is repeated for arm 'baseline' in rows 0, 1" in capsys.readouterr().err


def test_a_float_stored_id_is_refused_as_a_float(monkeypatch, capsys):
    """docs/benchmarking-and-comparison.md: a reader of arm scores rejects a float id before the repeat rule."""
    assert _cli(monkeypatch, *AGREEMENT, "--answers", _scored((1, BOTH), (1.0, BOTH))) == 2
    assert "question_id must be a string or an integer, got 1.0" in capsys.readouterr().err


@pytest.mark.parametrize("rows", [*READ.values(), [("q1", ("baseline",)), ("q1", ("skill",))]],
                         ids=[*READ, "one id, different arms"])
@pytest.mark.parametrize("measure", ["stored", "checklist"])
def test_scores_that_hide_nothing_are_compared(monkeypatch, measure, rows):
    """docs/benchmarking-and-comparison.md: distinct ids, and one id over different arms, lose nothing."""
    argv = (["--answers", _scored(*rows)] if measure == "stored"
            else ["--answers", _answers(("q1", BOTH)), "--checklist", _coverage(*rows)])
    assert _cli(monkeypatch, *AGREEMENT, *argv) == 0
    assert Path("out.json").exists()


def test_a_row_with_no_stored_score_hides_nothing(monkeypatch):
    """docs/benchmarking-and-comparison.md: a null aggregate replaces no score, so the second row of the id is read."""
    path = _scored(("q1", BOTH), ("q1", BOTH))
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    doc["evaluations"][1]["scores"] = {arm: {"aggregate": None} for arm in BOTH}
    assert _cli(monkeypatch, *AGREEMENT, "--answers", _write(path, doc)) == 0


def test_an_older_file_of_fallback_ids_is_compared_with_no_stored(monkeypatch, capsys):
    """docs/benchmarking-and-comparison.md: ``unknown_q`` rows are refused as stored scores, read with `--no-stored`."""
    older = _scored(("unknown_q", BOTH), ("unknown_q", BOTH))
    argv = [*AGREEMENT, "--answers", older, "--checklist", _coverage(("q1", BOTH))]
    assert _cli(monkeypatch, *argv) == 2
    assert "'unknown_q' is repeated for arm 'baseline' in rows 0, 1; only one would be kept. Pass --no-stored" in (
        capsys.readouterr().err)
    assert _cli(monkeypatch, *argv, "--no-stored") == 0


def _eval(name: str, *qids: object, asks: int = 0) -> str:
    """A binary eval file of answer rows with these ids, then *asks* ask rows with the first one."""
    rows = [{"question_id": qid, "question_text": "How?", "with_docs": {"aggregate": 60 + i},
             "without_docs": {"aggregate": 50}, "delta": 10 + i} for i, qid in enumerate(qids)]
    rows += [{**rows[0], "expected_outcome": "ask"} for _ in range(asks)]
    return _write(name, {"evaluations": rows})


def _saved(monkeypatch, *qids: object, asks: int = 0) -> str:
    """The path `baseline save` wrote for an eval of these rows, saved as ``b``."""
    assert _cli(monkeypatch, "baseline", "save", "--from-eval", _eval("base.json", *qids, asks=asks), "--name", "b") == 0
    return str(Path("baselines/eval/b.json"))


#: the answer ids of a file with a repeat, the id the message names, and the rows
ID_SHAPES = {name: ([qid for qid, _ in rows], named, at) for name, (rows, named, at) in SHAPES.items()}
GATES = [[], ["--strict"], ["--max-context-drop", "0"], ["--max-lift-drop", "0", "--strict"]]


@pytest.mark.parametrize("gate", GATES, ids=["no gate", "strict", "context drop", "lift drop, strict"])
@pytest.mark.parametrize("shape", ID_SHAPES)
@pytest.mark.parametrize("side", ["--baseline", "--eval"])
def test_baseline_compare_refuses_two_rows_of_one_id_in_either_file(monkeypatch, capsys, side, shape, gate):
    """docs/benchmarking-and-comparison.md: exit 2, not the `--strict` or gate verdict, naming file, id and rows."""
    qids, named, at = ID_SHAPES[shape]
    saved = _saved(monkeypatch, *(qids if side == "--baseline" else ["q1"]))
    current = _eval("current.json", *(qids if side == "--eval" else ["q1"]))
    assert _cli(monkeypatch, "baseline", "compare", "--eval", current, "--baseline", "b", *gate) == 2
    path = saved if side == "--baseline" else current
    assert (f"Error: {side} {path}: question id {named} is repeated in rows {at}; "
            "only one would be kept") in capsys.readouterr().err


@pytest.mark.parametrize("qids", [("q1", "q2"), (1, "1.0")], ids=["distinct ids", "a float-like string"])
def test_baseline_compare_reads_distinct_ids_and_ask_rows_of_an_id(monkeypatch, qids):
    """docs/benchmarking-and-comparison.md: ask rows are not compared, so they hide nothing."""
    _saved(monkeypatch, *qids, asks=2)
    assert _cli(monkeypatch, "baseline", "compare", "--eval", _eval("current.json", *qids, asks=2),
                "--baseline", "b") == 0


def test_baseline_compare_refuses_a_float_id_as_a_float(monkeypatch, capsys):
    """docs/benchmarking-and-comparison.md: an eval reader rejects a float id before the repeat rule."""
    _saved(monkeypatch, "q1")
    assert _cli(monkeypatch, "baseline", "compare", "--eval", _eval("current.json", 1, 1.0), "--baseline", "b") == 2
    assert "question_id must be a string or an integer, got 1.0" in capsys.readouterr().err


def _plugin_run(name: str, plugin_set: str, *qids: object, asks: int = 0) -> str:
    """A judged ``arms.v1`` run with these answer rows, then *asks* ask rows with the first id."""
    rows = [(qid, "answer") for qid in qids] + [(qids[0], "ask")] * asks
    return _write(name, {
        "schema_version": "arms.v1", "library_name": "x", "model": "m", "provider": "openai", "harness": "agent",
        "judge_model": "j", "judge_provider": "openai", "plugin_set": plugin_set,
        "plugin_set_id": "sha256:" + ("0" if plugin_set == "none" else "1") * 64, "plugins": [],
        "arms": list(BOTH), "baseline_arm": "baseline", "total_questions": len(rows), "cost_summary": {},
        "answers": [{"question_id": qid, "question_text": "How?", "expected_outcome": outcome,
                     "arms": {a: {"answer": a, "metrics": {}} for a in BOTH}} for qid, outcome in rows],
        "evaluations": [{"question_id": qid, "expected_outcome": outcome,
                         "scores": {a: {"aggregate": 10 + i} for a in BOTH}} for i, (qid, outcome) in enumerate(rows)]})


def _plugin_delta(monkeypatch, control: str, plugin: str) -> int:
    return _cli(monkeypatch, "arms", "plugin-delta", "--baseline", control, "--plugin-json", plugin, "--out", "out.json")


@pytest.mark.parametrize("shape", ID_SHAPES)
@pytest.mark.parametrize("side", ["--baseline", "--plugin-json"])
def test_plugin_delta_refuses_two_rows_of_one_id_in_either_run(monkeypatch, capsys, side, shape):
    """docs/benchmarking-and-comparison.md: exit 2 naming the flag, file, id and rows, a repeat in one run included."""
    qids, named, at = ID_SHAPES[shape]
    control = _plugin_run("control.json", "none", *(qids if side == "--baseline" else ["q1"]))
    plugin = _plugin_run("plugin.json", "caveman", *(qids if side == "--plugin-json" else ["q1"]))
    assert _plugin_delta(monkeypatch, control, plugin) == 2
    path = control if side == "--baseline" else plugin
    assert (f"Error: cannot compute plugin delta: {side} {path}: question id {named} is repeated in rows {at}; "
            "only one would be kept") in capsys.readouterr().err
    assert not Path("out.json").exists()


@pytest.mark.parametrize("qids", [("q1", "q2"), (1, "1.0")], ids=["distinct ids", "a float-like string"])
def test_plugin_delta_pairs_distinct_ids_beside_ask_rows_of_an_id(monkeypatch, qids):
    """docs/benchmarking-and-comparison.md: ask rows are not paired, so they hide nothing."""
    runs = [_plugin_run(f"{p}.json", p, *qids, asks=2) for p in ("none", "caveman")]
    assert _plugin_delta(monkeypatch, *runs) == 0
    assert json.loads(Path("out.json").read_text(encoding="utf-8"))["score_deltas"]["skill"]["n"] == 2


def test_plugin_delta_refuses_a_float_id_as_a_float(monkeypatch, capsys):
    """docs/benchmarking-and-comparison.md: an arms reader rejects a float id before the repeat rule."""
    control, plugin = _plugin_run("control.json", "none", 1, 1.0), _plugin_run("plugin.json", "caveman", "q1")
    assert _plugin_delta(monkeypatch, control, plugin) == 2
    assert "question_id must be a string or an integer, got 1.0" in capsys.readouterr().err


def test_the_matrix_rollup_warns_of_a_repeated_id_where_it_pairs_a_cell(tmp_path):
    """docs/benchmarking-and-comparison.md: the matrix rollup pairs cells by the same comparison, so it says why not."""
    from dokimi.eval.matrix_rollup import _paired_plugin_deltas

    cells = [(p, tmp_path / f"{p}.json", json.loads(Path(_plugin_run(f"{p}.json", p, "q1", "q1")).read_text("utf-8")))
             for p in ("none", "caveman")]
    deltas, warnings = _paired_plugin_deltas(cells, tmp_path)
    assert deltas == []
    assert "baseline: question id 'q1' is repeated in rows 0, 1" in warnings[0]


def _knowledge(qids: list, answered: list) -> str:
    """A knowledge run: ``k/eval/x.json`` with rows of *qids*, and its answers file with rows of *answered*."""
    for part in ("k/eval", "k/answers"):
        Path(part).mkdir(parents=True, exist_ok=True)
    _write("k/answers/x.json", {"run_intent": "knowledge", "answers": [
        {"question_id": qid, "question_text": "How?", "with_docs": None, "without_docs": {"answer": f"answer {i}"}}
        for i, qid in enumerate(answered)]})
    return _write("k/eval/x.json", {"run_intent": "knowledge", "evaluations": [
        {"question_id": qid, "question_text": "How?", "with_docs": None, "without_docs": {"aggregate": 60 + i}}
        for i, qid in enumerate(qids)]})


def _report_eval(monkeypatch, path: str) -> int:
    return _cli(monkeypatch, "report", "eval", "--eval", path, "--product", "x", "--out", "r.md")


def _qa_answers(condition: str = "without_docs") -> list:
    rows = json.loads(Path("r.qa.json").read_text(encoding="utf-8"))["records"]
    return [row[f"{condition}_answer"] for row in rows]


@pytest.mark.parametrize("shape", ID_SHAPES)
def test_report_eval_gives_no_answer_for_an_id_two_answers_rows_hold(monkeypatch, capsys, shape):
    """docs/benchmarking-and-comparison.md: a warning names the id and rows, the sidecar holds no answer for it, exit 0."""
    qids, named, at = ID_SHAPES[shape]
    path = _knowledge([qids[0], "other"], [*qids, "other"])
    assert _report_eval(monkeypatch, path) == 0
    assert (f"⚠ {Path('k/answers/x.json')} answers: question id {named} is repeated in rows {at}; "
            "no answer for it in the Q&A sidecar") in capsys.readouterr().err
    assert _qa_answers() == [None, f"answer {len(qids)}"]


def test_report_eval_reads_distinct_answer_ids_and_drops_a_float_row(monkeypatch, capsys):
    """docs/benchmarking-and-comparison.md: ``"1.0"`` beside ``1`` is another id; an answers row with a float id is dropped."""
    assert _report_eval(monkeypatch, _knowledge([1, "1.0"], [1, "1.0"])) == 0
    assert _qa_answers() == ["answer 0", "answer 1"]
    assert "repeated" not in capsys.readouterr().err
    assert _report_eval(monkeypatch, _knowledge([1], [1, 1.0])) == 0
    assert _qa_answers() == ["answer 0"]
    assert "question_id must be a string or an integer, got 1.0" in capsys.readouterr().err


def test_a_paired_report_eval_gives_no_answer_for_a_repeated_answers_id(monkeypatch, capsys):
    """docs/benchmarking-and-comparison.md: the paired page's sidecar follows the same rule."""
    _write("answers.json", {"answers": [{"question_id": "q1", "question_text": "How?", "with_docs": {"answer": text},
                                         "without_docs": {"answer": text}} for text in ("first", "second")]})
    Path("eval").mkdir()
    Path("answers").mkdir()
    Path("answers.json").rename("answers/x.json")
    path = _eval("eval/x.json", "q1")
    assert _report_eval(monkeypatch, path) == 0
    assert _qa_answers("with_docs") == [None] == _qa_answers()
    assert "question id 'q1' is repeated in rows 0, 1" in capsys.readouterr().err


@pytest.mark.parametrize("shape", ID_SHAPES)
@pytest.mark.parametrize("page", ["paired", "knowledge"])
def test_report_eval_refuses_two_evaluation_rows_of_one_id(monkeypatch, capsys, page, shape):
    """docs/benchmarking-and-comparison.md: both rows would be counted, so exit 2 before any page is written."""
    qids, named, at = ID_SHAPES[shape]
    path = _eval("x.json", *qids) if page == "paired" else _knowledge(qids, ["q9"])
    assert _report_eval(monkeypatch, path) == 2
    assert (f"Error: --eval {path} evaluations: question id {named} is repeated in rows {at}; "
            "only one would be kept") in capsys.readouterr().err
    assert not Path("r.md").exists()


def test_the_paired_page_generator_refuses_two_evaluation_rows_on_its_own():
    """docs/benchmarking-and-comparison.md: ``eval_report.generate_report``, called directly, follows the same rule."""
    from dokimi.files import InputError
    from dokimi.report.eval_report import generate_report

    with pytest.raises(InputError, match="question id 'q1' is repeated in rows 0, 1"):
        generate_report(_eval("x.json", "q1", "q1"), "r.md")


def test_report_eval_counts_an_ask_row_beside_an_answer_row_of_one_id(monkeypatch, capsys):
    """docs/benchmarking-and-comparison.md: ask rows have their own section; two of one id are refused like answer rows."""
    assert _report_eval(monkeypatch, _eval("x.json", "q1", asks=1)) == 0
    assert _report_eval(monkeypatch, _eval("y.json", "q1", asks=2)) == 2
    assert "question id 'q1' is repeated in rows 1, 2" in capsys.readouterr().err


def test_report_eval_refuses_a_float_evaluation_id_as_a_float(monkeypatch, capsys):
    """docs/benchmarking-and-comparison.md: an eval reader rejects a float id before the repeat rule."""
    assert _report_eval(monkeypatch, _eval("x.json", 1, 1.0)) == 2
    assert "question_id must be a string or an integer, got 1.0" in capsys.readouterr().err


def _questions(*ids: object) -> str:
    return _write("q.json", {"questions": [{"id": qid, "question": f"Question {i}?"} for i, qid in enumerate(ids)]})


def _report_generate(monkeypatch, questions: str) -> int:
    return _cli(monkeypatch, "report", "generate", "--eval", _eval("e.json", 1), "--questions", questions,
                "--product", "x", "--out", "g.md")


@pytest.mark.parametrize("ids, named, at", [
    *ID_SHAPES.values(),
    ([1, 1.0], "'1'", "0, 1"),
    ([2.0, "q", 2], "'2'", "0, 2"),
], ids=[*ID_SHAPES, "an integer and its whole float", "a whole float first"])
def test_report_generate_refuses_two_questions_of_one_id(monkeypatch, capsys, ids, named, at):
    """docs/methodology.md: exit 2 naming the file, the id, the records and `--questions`."""
    questions = _questions(*ids)
    assert _report_generate(monkeypatch, questions) == 2
    err = capsys.readouterr().err
    assert f"Error: duplicate question ids in {questions}: {named}; {named} is the id of questions {at};" in err
    assert "(the --questions file)" in err
    assert not Path("g.md").exists()


def test_report_generate_reads_a_float_like_string_beside_its_integer(monkeypatch):
    """docs/methodology.md: the string ``"1.0"`` beside ``1`` is two ids."""
    assert _report_generate(monkeypatch, _questions(1, "1.0")) == 0


#: (the two ids of a question set, the id the message names)
SET_SHAPES = {
    "an integer and its whole float": ((1, 1.0), "'1'"),
    "an integer and its string": ((1, "1"), "'1'"),
    "one string twice": (("q1", "q1"), "'q1'"),
}
SET_TEXTS = ("How do I install the library on Linux?", "Which allocator does the flow graph use?")


def _set(name: str, ids: tuple, texts: tuple[str, str] = SET_TEXTS) -> str:
    return _write(name, {"questions": [{"id": qid, "question": text} for qid, text in zip(ids, texts, strict=True)]})


def _refused(err: str, flag: str, path: str, named: str) -> None:
    assert f"Error: {flag}: duplicate question ids in {path}: {named}; {named} is the id of questions 0, 1;" in err


def _propose(monkeypatch, option: str, path: str, *, holdout: bool) -> int:
    """`skill propose` with *path* as *option*; ``--max-evals 1`` ends a run that read every set, before any call."""
    Path("skill").mkdir()
    Path("skill/SKILL.md").write_text("---\nname: skill\ndescription: d\n---\nBody.\n", encoding="utf-8")
    sets = {name: _write(f"{name}.json", {"questions": [{"id": name, "question": f"What is {name}?"}]})
            for name in ("train", "validation", "holdout")}
    sets[option] = path
    if not holdout:
        del sets["holdout"]
    return _cli(monkeypatch, "skill", "propose", "skill", "--engine", "gepa", "--max-evals", "1", "--product", "x",
                "--answerer", "anthropic/claude-haiku-5-5", "--judge", "anthropic/claude-sonnet-5-5",
                "--model", "openai/gpt-4o-mini", "--out-dir", "proposal",
                *[word for name, file in sets.items() for word in (f"--{name}-questions", file)])


PROPOSE = [("train", False), ("validation", False), ("train", True), ("validation", True), ("holdout", True)]


@pytest.mark.parametrize("option, holdout", PROPOSE)
@pytest.mark.parametrize("shape", SET_SHAPES)
def test_skill_propose_refuses_two_questions_of_one_id(provider_calls, monkeypatch, capsys, shape, option, holdout):
    """docs/methodology.md: exit 2 naming the flag, file, id and records, before any model call."""
    ids, named = SET_SHAPES[shape]
    path = _set("q.json", ids)
    assert _propose(monkeypatch, option, path, holdout=holdout) == 2
    _refused(capsys.readouterr().err, f"--{option}-questions", path, named)
    assert provider_calls.calls == []


@pytest.mark.parametrize("option, holdout", PROPOSE)
def test_skill_propose_reads_a_set_of_distinct_ids(provider_calls, monkeypatch, capsys, option, holdout):
    """docs/methodology.md: two ids are two records, so the run goes on to its next check."""
    assert _propose(monkeypatch, option, _set("q.json", (1, "1.0")), holdout=holdout) == 2
    assert "--max-evals must cover" in capsys.readouterr().err
    assert provider_calls.calls == []


def _evaluate(monkeypatch, path: str) -> int:
    Path("docs").mkdir()
    return _cli(monkeypatch, "evaluate", "--product", "x", "--description", "d", "--doc-source", "local:docs",
                "--model", "anthropic/claude-haiku-5-5", "--judge", "openai/gpt-4o-mini", "--questions", path,
                "--out-dir", "run")


@pytest.mark.parametrize("shape", SET_SHAPES)
def test_evaluate_refuses_two_questions_of_one_id(provider_calls, monkeypatch, capsys, shape):
    """docs/methodology.md: `evaluate --questions` exits 2 before any model call."""
    ids, named = SET_SHAPES[shape]
    path = _set("q.json", ids)
    assert _evaluate(monkeypatch, path) == 2
    _refused(capsys.readouterr().err, "--questions", path, named)
    assert provider_calls.calls == []


def test_evaluate_reads_a_set_of_distinct_ids(monkeypatch, capsys):
    """docs/methodology.md: two ids are two records, so the pipeline goes on to its persona step."""
    from dokimi.files import InputError
    from dokimi.orchestrator.pipeline import EvaluationPipeline

    def personas(self, results):
        raise InputError("reached the persona step")

    monkeypatch.setattr(EvaluationPipeline, "_personas_step", personas)
    assert _evaluate(monkeypatch, _set("q.json", (1, "1.0"))) == 2
    assert "Error: reached the persona step" in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["--questions-from", None])
def test_a_refused_set_is_an_input_error_only_when_a_flag_named_it(flag):
    """docs/methodology.md: from a flag it is exit 2; a Python caller catches the schema refusal either way."""
    from dokimi.artifacts import ArtifactValidationError
    from dokimi.files import InputError
    from dokimi.orchestrator.question_sets import load_questions_payload

    path = Path(_set("q.json", (1, 1.0)))
    with pytest.raises(ArtifactValidationError) as refused:
        load_questions_payload(path, flag)
    assert isinstance(refused.value, InputError) is (flag is not None)
    assert str(refused.value).startswith(f"{flag}: duplicate" if flag else "duplicate")


def _refine(monkeypatch, path: str, *extra: str) -> int:
    return _cli(monkeypatch, "eval", "questions", "refine", "--product", "x", "--questions", path,
                "--out", "refined.json", *extra)


@pytest.mark.parametrize("extra", [[], ["--dry-run"], ["--fill-gaps"]], ids=["run", "dry run", "fill gaps"])
@pytest.mark.parametrize("shape", SET_SHAPES)
def test_refine_refuses_two_questions_of_one_id_that_it_would_keep(provider_calls, monkeypatch, capsys, shape, extra):
    """docs/methodology.md: exit 2 naming the flag, file, id and records, before any model call."""
    ids, named = SET_SHAPES[shape]
    path = _set("q.json", ids)
    assert _refine(monkeypatch, path, *extra) == 2
    assert (f"Error: --questions {path}: duplicate question ids {named}; {named} is the id of questions 0, 1;"
            in capsys.readouterr().err)
    assert provider_calls.calls == []
    assert not Path("refined.json").exists()


@pytest.mark.parametrize("ids, texts, kept", [
    ((1, "1.0"), SET_TEXTS, 2),
    ((1, 1.0), (SET_TEXTS[0], SET_TEXTS[0]), 1),
], ids=["distinct ids", "a repeat its filters drop"])
def test_refine_reads_a_set_its_save_accepts(monkeypatch, ids, texts, kept):
    """docs/methodology.md: a repeat the filters drop is repaired."""
    assert _refine(monkeypatch, _set("q.json", ids, texts)) == 0
    assert len(json.loads(Path("refined.json").read_text(encoding="utf-8"))["questions"]) == kept


def test_repeated_ask_rows_hide_nothing_from_judge_agreement(provider_calls, monkeypatch):
    """docs/benchmarking-and-comparison.md: an ask row is not judged by `eval judge agreement`."""
    Path("answers.json").write_text(json.dumps({"answers": [
        {"question_id": "q1", "question_text": "How?", "arms": {a: {"answer": a} for a in BOTH}},
        *[{"question_id": "q1", "question_text": "Which?", "expected_outcome": "ask",
           "arms": {a: {"answer": a} for a in BOTH}} for _ in range(2)]]}), encoding="utf-8")
    provider_calls.push(SCORE, SCORE)
    assert _cli(monkeypatch, *PAID["eval judge agreement"][0], "--answers", "answers.json") == 0
    assert len(provider_calls.calls) == 2
