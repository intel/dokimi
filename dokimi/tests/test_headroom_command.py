# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for ``eval headroom``: the command, its refusals and its exit codes.

Runs are built as arms.v1 payloads in memory; no model is called.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

import pytest

from dokimi import records
from dokimi.cli import build_parser
from dokimi.commands.headroom import cmd_eval_headroom
from dokimi.files import InputError
from dokimi.eval.headroom import (
    CEILING, DEFAULT_CEILING, DEFAULT_FLOOR, DEFAULT_MIN_REPS, FLOOR, _fmt, check_thresholds, format_table,
    headroom,
)
from tests.headroom_fixtures import _flags, _run


from tests.cli_refusal import refusal

def _args(paths, **overrides):
    base = {"arms": [str(p) for p in paths], "no_skill_arm": None, "ceiling": 0.9, "floor": 0.0,
            "min_reps": 3, "output": None}
    return argparse.Namespace(**{**base, **overrides})


def test_command_writes_a_headroom_artifact_and_prints_the_table(tmp_path, capsys):
    arms_path = tmp_path / "arms.json"
    arms_path.write_text(json.dumps({"baseline_arm": "baseline", "answers": [
        {"question_id": "1", "question_text": "q", "arms": {"baseline": {"answer": "a"}, "skill": {"answer": "b"}}}],
        "evaluations": [{"question_id": "1", "scores": {"baseline": {"aggregate": 93}, "skill": {"aggregate": 94}}}]}))
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args([arms_path], output=out))
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["schema_version"] == "headroom.v1"
    assert saved["items"][0]["flag"] == CEILING and saved["inputs"] == [str(arms_path)]
    printed = capsys.readouterr().out
    assert "ceiling" in printed and f"Wrote headroom artifact to {out}" in printed


def test_command_refuses_an_unreadable_input_as_input_error(tmp_path):
    with pytest.raises(InputError, match="cannot read .*missing.json"):
        cmd_eval_headroom(_args([tmp_path / "missing.json"]))


def _arms_file(path, scores, baseline="baseline"):
    """An arms.v1 file on disk: ``scores`` is ``{question_id: {arm: aggregate}}``."""
    payload = {"baseline_arm": baseline,
               "answers": [{"question_id": qid, "question_text": f"question {qid}",
                            "arms": {arm: {"answer": "x"} for arm in arms}}
                           for qid, arms in scores.items()],
               "evaluations": [{"question_id": qid,
                                "scores": {arm: {"aggregate": v} for arm, v in arms.items()}}
                               for qid, arms in scores.items()]}
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_command_accepts_a_threshold_below_one_score_step(tmp_path):
    # Aggregates 0.4 and 0.6 are 0.004 and 0.006 on 0-1: a floor of 0.005 tells them apart.
    path = _arms_file(tmp_path / "arms.json", {"1": {"baseline": 0.4, "skill": 0.4}, "2": {"baseline": 0.6, "skill": 0.4}})
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args([path], floor=0.005, min_reps=1, output=out))
    flags = {i["question_id"]: i["flag"] for i in json.loads(out.read_text(encoding="utf-8"))["items"]}
    assert flags == {"1": FLOOR, "2": None}


def test_a_threshold_below_one_score_step_splits_scores_the_table_shows_exactly():
    # 0.9049 is below a ceiling of 0.905 and must show as such; a value shown as 0.90 would read as above it.
    run = _run([("1", {"baseline": 90.5, "skill": 90.5}), ("2", {"baseline": 90.49, "skill": 90.49}),
                ("3", {"baseline": 0.004, "skill": 0.004})])
    result = headroom([run], ceiling=0.905, min_reps=9)
    assert _flags(result) == {"1": CEILING, "2": None, "3": None}
    table = format_table(result)
    assert "0.905 " in table and "0.9049" in table and "0.00004" in table


def test_an_arm_the_run_declares_but_an_item_lacks_is_unscored_for_that_item():
    payload = {"baseline_arm": "baseline", "arms": ["baseline", "skill", "other"],
               "answers": [{"question_id": "1", "question_text": "q",
                            "arms": {"baseline": {"answer": "x"}, "skill": {"answer": "x"}}}],
               "evaluations": [{"question_id": "1",
                                "scores": {"baseline": {"aggregate": 0}, "skill": {"aggregate": 0}}}]}
    item = headroom([records.read(payload, source="test")], min_reps=1)["items"][0]
    assert item["unscored_arms"] == ["other"] and item["flag"] == FLOOR


def test_command_refuses_an_unknown_no_skill_arm_and_lists_the_arms(tmp_path, capsys):
    path = _arms_file(tmp_path / "arms.json", {"1": {"baseline": 99, "skill": 99}})
    with refusal() as exc:
        cmd_eval_headroom(_args([path], no_skill_arm="basline"))
    assert exc.code == 2
    err = exc.err
    assert "'basline'" in err and "the arms are: baseline, skill" in err


def test_repeated_input_files_count_as_one_run(tmp_path, capsys):
    one = _arms_file(tmp_path / "run1.json", {"1": {"baseline": 95, "skill": 95}})
    copy = tmp_path / "copy.json"
    copy.write_bytes(one.read_bytes())
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args([one, one, one, copy], output=out))
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["runs"] == 1 and saved["inputs"] == [str(one)]
    assert saved["items"][0]["reps"] == 1 and saved["items"][0]["provisional"] is True
    err = capsys.readouterr().err
    assert err.count("counted once") == 3 and f"skipped {copy}: same content as {one}, counted once" in err


def test_distinct_input_files_each_count_as_a_run(tmp_path):
    paths = [_arms_file(tmp_path / f"run{i}.json", {"1": {"baseline": 95 - i, "skill": 95}}) for i in range(3)]
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args(paths, output=out))
    saved = json.loads(out.read_text(encoding="utf-8"))
    item = saved["items"][0]
    assert (saved["runs"], item["reps"], item["provisional"], item["flag"]) == (3, 3, False, CEILING)


@pytest.mark.parametrize("field, value", [("model", "other-model"), ("judge_model", "other-judge"),
                                          ("library_name", "other-library"), ("run_config", {"max_tokens": 9})])
def test_command_refuses_runs_of_different_configurations(tmp_path, capsys, field, value):
    one = _arms_file(tmp_path / "run1.json", {"1": {"baseline": 95, "skill": 95}})
    two = _arms_file(tmp_path / "run2.json", {"1": {"baseline": 94, "skill": 95}})
    for path, extra in ((one, {}), (two, {field: value})):
        data = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**data, "model": "m", "judge_model": "j", "library_name": "lib",
                                    "run_config": {"max_tokens": 5, "seed": 1}, **extra}), encoding="utf-8")
    out = tmp_path / "headroom.json"
    with refusal() as exc:
        cmd_eval_headroom(_args([one, two], output=out))
    assert exc.code == 2 and not out.exists()
    assert f"Error: {two} is not a repetition of {one}" in exc.err


def test_runs_that_differ_only_in_the_seed_are_repetitions(tmp_path):
    paths = []
    for seed in (1, 2):
        path = _arms_file(tmp_path / f"run{seed}.json", {"1": {"baseline": 95, "skill": 95 - seed}})
        data = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**data, "model": "m", "run_config": {"max_tokens": 5, "seed": seed}}),
                        encoding="utf-8")
        paths.append(path)
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args(paths, output=out))
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert (saved["runs"], saved["items"][0]["reps"]) == (2, 2)


def test_command_exits_2_when_the_output_cannot_be_written(tmp_path, capsys):
    path = _arms_file(tmp_path / "arms.json", {"1": {"baseline": 95, "skill": 95}})
    blocker = tmp_path / "a-file"
    blocker.write_text("not a directory, so --out cannot be written beneath it", encoding="utf-8")
    with refusal() as exc:
        cmd_eval_headroom(_args([path], output=blocker / "headroom.json"))
    assert exc.code == 2  # the exit-code table in docs/quickstart.md: an unwritable output is 2
    assert exc.err.startswith(f"Error: cannot write {blocker / 'headroom.json'}: ")


@pytest.mark.parametrize("spelling", ["dir", "dot", "dot-slash", "absent-with-slash", "absent-with-slash-dot",
                                       "file-with-slash"])
def test_command_exits_2_when_the_output_is_a_directory(tmp_path, monkeypatch, capsys, spelling):
    # A directory output would raise ValueError ("."), fail on the directory, or (spelled with a
    # slash, not existing yet) write a plain file under the directory's name: refuse all up front.
    path = _arms_file(tmp_path / "arms.json", {"1": {"baseline": 95, "skill": 95}})
    (tmp_path / "out").mkdir()
    (tmp_path / "existing.json").write_text("keep", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    out = {"dir": str(tmp_path / "out"), "dot": ".", "dot-slash": "./",
           "absent-with-slash": str(tmp_path / "newdir") + "/",
           "absent-with-slash-dot": str(tmp_path / "newdir") + "/.",
           "file-with-slash": str(tmp_path / "existing.json") + "/"}[spelling]
    with refusal() as exc:
        cmd_eval_headroom(_args([path], output=out))
    assert exc.code == 2
    assert "is not a file name" in exc.err
    assert not (tmp_path / "newdir").exists()
    assert (tmp_path / "existing.json").read_text(encoding="utf-8") == "keep"


def test_an_output_whose_directory_check_cannot_stat_does_not_crash_the_guard(tmp_path, monkeypatch, capsys):
    # A parent without search permission makes is_dir() raise PermissionError on Python 3.12 and 3.13.
    # The check must treat that path as not a directory and let the save report it, as before.
    import pathlib

    arms = _arms_file(tmp_path / "arms.json", {"1": {"baseline": 99, "skill": 99}})
    out = tmp_path / "locked.json"
    real_is_dir = pathlib.Path.is_dir

    def is_dir(self):
        if self.name == out.name:
            raise PermissionError(13, "Permission denied", str(self))
        return real_is_dir(self)

    monkeypatch.setattr(pathlib.Path, "is_dir", is_dir)
    try:
        cmd_eval_headroom(_args([arms], output=out))
        code = 0
    except SystemExit as exc:
        code = exc.code
    assert code == 0 and out.exists()  # the simulated stat error is not a refusal: the save writes


def test_command_refuses_an_output_spelled_through_a_dotdot_to_an_input(tmp_path, capsys):
    # The same file under another spelling: the input as given, the output as sub/../arms.json.
    path = _arms_file(tmp_path / "arms.json", {"1": {"baseline": 99, "skill": 99}})
    (tmp_path / "sub").mkdir()
    before = path.read_bytes()
    with refusal() as exc:
        cmd_eval_headroom(_args([str(path)], output=str(tmp_path / "sub" / ".." / "arms.json")))
    assert exc.code == 2
    assert path.read_bytes() == before
    assert "overwrite" in exc.err


def test_command_refuses_a_question_id_repeated_within_one_file(tmp_path, capsys):
    path = tmp_path / "dup.json"
    path.write_text(json.dumps({"baseline_arm": "baseline", "answers": [
        {"question_id": "1", "question_text": "q", "arms": {"baseline": {"answer": "a"}}},
        {"question_id": "1", "question_text": "q", "arms": {"baseline": {"answer": "b"}}}]}))
    with refusal() as exc:
        cmd_eval_headroom(_args([path]))
    assert exc.code == 2
    err = exc.err
    assert str(path) in err and "question_id '1' appears more than once" in err


def test_command_passes_non_default_thresholds_to_the_analysis(tmp_path):
    # With the defaults neither item is flagged: 0.6 < 0.9, and 0.15 > 0.0.
    path = _arms_file(tmp_path / "arms.json", {"1": {"baseline": 60, "skill": 10},
                                               "2": {"baseline": 5, "skill": 15}})
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args([path], ceiling=0.5, floor=0.2, min_reps=1, output=out))
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert {i["question_id"]: i["flag"] for i in saved["items"]} == {"1": CEILING, "2": FLOOR}
    assert saved["thresholds"] == {"ceiling": 0.5, "floor": 0.2, "min_reps": 1, "min_gap": 0.05}
    assert [i["provisional"] for i in saved["items"]] == [False, False]


def test_the_registered_options_default_to_the_documented_thresholds(tmp_path):
    args = build_parser().parse_args(["eval", "headroom", str(tmp_path / "a.json")])
    assert (args.ceiling, args.floor, args.min_reps) == (DEFAULT_CEILING, DEFAULT_FLOOR, DEFAULT_MIN_REPS)
    assert (args.no_skill_arm, args.output) == (None, None)
    assert args.func is cmd_eval_headroom


def test_the_registered_options_reach_the_analysis_through_the_real_parser(tmp_path):
    path = _arms_file(tmp_path / "arms.json", {"1": {"baseline": 60, "skill": 10},
                                               "2": {"baseline": 5, "skill": 15}})
    out = tmp_path / "headroom.json"
    args = build_parser().parse_args(["eval", "headroom", str(path), "--ceiling", "0.5", "--floor", "0.2",
                                      "--min-reps", "1", "--baseline-arm", "baseline", "--out", str(out)])
    args.func(args)
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["thresholds"] == {"ceiling": 0.5, "floor": 0.2, "min_reps": 1, "min_gap": 0.05}
    assert {i["question_id"]: i["flag"] for i in saved["items"]} == {"1": CEILING, "2": FLOOR}


def test_command_reads_a_file_with_no_questions(tmp_path, capsys):
    path = tmp_path / "empty.json"
    path.write_text(json.dumps({"baseline_arm": "baseline", "answers": [], "evaluations": []}), encoding="utf-8")
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args([path], output=out))
    assert "(no item is flagged or provisional)" in capsys.readouterr().out
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["items"] == [] and saved["summary"]["items"] == 0 and saved["runs"] == 1


def test_command_refuses_a_file_nothing_was_judged_in(tmp_path, capsys):
    path = tmp_path / "unjudged.json"
    path.write_text(json.dumps({"baseline_arm": "baseline", "answers": [
        {"question_id": "1", "question_text": "q", "arms": {"baseline": {"answer": "a"}, "skill": {"answer": "b"}}}]}),
        encoding="utf-8")
    out = tmp_path / "headroom.json"
    with refusal() as exc:
        cmd_eval_headroom(_args([path], output=out))
    assert exc.code == 2 and not out.exists()
    assert "no run scored the no-skill arm 'baseline'" in exc.err


def test_command_refuses_a_wrong_baseline_name_with_exit_2(tmp_path, capsys):
    path = _arms_file(tmp_path / "arms.json", {"1": {"no_skill": 100, "skill": 50}}, baseline="control")
    with refusal() as exc:
        cmd_eval_headroom(_args([path]))
    assert exc.code == 2
    assert "pass --baseline-arm" in exc.err


def test_command_exits_2_on_an_input_nested_too_deep_to_read(tmp_path, capsys):
    path = tmp_path / "deep.json"
    path.write_text("[" * 100000, encoding="utf-8")
    with pytest.raises(InputError, match="not valid JSON"):
        cmd_eval_headroom(_args([path]))


@pytest.mark.parametrize(("field", "value", "kind"), [
    ("run_config", "bad", "object"), ("run_config", 5, "object"), ("run_config", ["max_tokens"], "object"),
    ("arms", 5, "array"), ("arms", "baseline", "array"), ("arms", {"baseline": 1}, "array"),
    ("arms", [1, "baseline"], "array of strings"),
])
def test_command_exits_2_when_top_level_metadata_has_the_wrong_shape(tmp_path, capsys, field, value, kind):
    path = _arms_file(tmp_path / "run.json", {"1": {"baseline": 95}})
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, field: value}), encoding="utf-8")
    with refusal() as exc:
        cmd_eval_headroom(_args([path]))
    assert exc.code == 2
    assert f"Error: {path}: {field} must be a JSON {kind}" in exc.err


@pytest.mark.parametrize("value", [5, "3", [], ["top_k"], {"top_k": []}])
def test_a_retrieval_of_the_wrong_shape_reads_as_none_and_is_no_refusal(tmp_path, value):
    """replicate_key reads ``retrieval`` too, but through retrieval_of: a wrong type is "not recorded", not a crash or exit 2."""
    one = _arms_file(tmp_path / "one.json", {"1": {"baseline": 95}})
    two = _arms_file(tmp_path / "two.json", {"1": {"baseline": 90}})
    data = json.loads(two.read_text(encoding="utf-8"))
    two.write_text(json.dumps({**data, "retrieval": value}), encoding="utf-8")
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args([one, two], output=out))
    assert json.loads(out.read_text(encoding="utf-8"))["runs"] == 2


def test_command_refuses_runs_that_asked_the_doc_source_for_different_breadths(tmp_path, capsys):
    one = _arms_file(tmp_path / "one.json", {"1": {"baseline": 95}})
    two = _arms_file(tmp_path / "two.json", {"1": {"baseline": 90}})
    for path, top_k in ((one, 5), (two, 3)):
        data = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**data, "retrieval": {"top_k": top_k}}), encoding="utf-8")
    with refusal() as exc:
        cmd_eval_headroom(_args([one, two]))
    assert exc.code == 2
    assert f"{two} is not a repetition of {one}" in exc.err


def test_command_exits_2_when_runs_were_judged_under_different_contexts(tmp_path, capsys):
    base = _arms_file(tmp_path / "a.json", {"1": {"baseline": 95}})
    other = tmp_path / "b.json"
    data = json.loads(base.read_text(encoding="utf-8"))
    other.write_text(json.dumps({**data, "judge_context": "treatment_material.v1"}), encoding="utf-8")
    with refusal() as exc:
        cmd_eval_headroom(_args([base, other]))
    assert exc.code == 2
    assert f"Error: {other} is not a repetition of {base}" in exc.err


def test_command_exits_2_on_a_mixed_judge_context(tmp_path, capsys):
    from dokimi.eval.judge_context import PROTOCOL_MIXED

    path = _arms_file(tmp_path / "run.json", {"1": {"baseline": 95}})
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, "judge_context": PROTOCOL_MIXED}), encoding="utf-8")
    with refusal() as exc:
        cmd_eval_headroom(_args([path]))
    assert exc.code == 2
    assert f"Error: {path}: judged some answers on the stored treatment material" in exc.err


def test_min_reps_must_be_a_positive_integer_at_the_parser(tmp_path, capsys):
    with refusal() as exc:
        build_parser().parse_args(["eval", "headroom", str(tmp_path / "a.json"), "--min-reps", "0"])
    assert exc.code == 2
    assert "--min-reps" in exc.err


def test_command_refuses_an_output_that_is_one_of_its_inputs(tmp_path, capsys):
    path = _arms_file(tmp_path / "arms.json", {"1": {"baseline": 99, "skill": 99}})
    before = path.read_bytes()
    with refusal() as exc:
        cmd_eval_headroom(_args([path], output=path))
    assert exc.code == 2
    assert path.read_bytes() == before
    assert "overwrite" in exc.err


def test_command_refuses_an_output_whose_rejected_sibling_is_an_input(tmp_path, capsys):
    # save_artifact deletes <output>.rejected after a good save: an input under that name would be lost.
    run = _arms_file(tmp_path / "run.json", {"1": {"baseline": 99, "skill": 99}})
    stale = tmp_path / "headroom.json.rejected"
    stale.write_bytes(run.read_bytes())
    before = stale.read_bytes()
    with refusal() as exc:
        cmd_eval_headroom(_args([stale], output=tmp_path / "headroom.json"))
    assert exc.code == 2
    assert stale.read_bytes() == before
    assert "overwrite" in exc.err


def test_an_output_whose_path_cannot_be_resolved_does_not_crash_the_guard(tmp_path, monkeypatch):
    # Python 3.12 and older raise RuntimeError from resolve() on a symlink loop; 3.13+ do not.
    # The guard must not turn that into a traceback: an unresolvable path is not an input.
    import pathlib

    arms = _arms_file(tmp_path / "arms.json", {"1": {"baseline": 99, "skill": 99}})
    out = tmp_path / "loop.json"
    real_resolve = pathlib.Path.resolve

    def resolve(self, *a, **k):
        if self.name == out.name:
            raise RuntimeError(f"Symlink loop from {self}")
        return real_resolve(self, *a, **k)

    monkeypatch.setattr(pathlib.Path, "resolve", resolve)
    cmd_eval_headroom(_args([arms], output=out))
    assert out.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_an_output_that_is_a_symlink_to_an_input_is_refused(tmp_path, capsys):
    path = _arms_file(tmp_path / "arms.json", {"1": {"baseline": 99, "skill": 99}})
    alias = tmp_path / "alias.json"
    os.symlink(path.name, alias)
    before = path.read_bytes()
    with refusal() as exc:
        cmd_eval_headroom(_args([path], output=alias))
    assert exc.code == 2
    assert path.read_bytes() == before
    assert "overwrite" in exc.err


def test_a_reserialized_copy_of_a_run_counts_once(tmp_path, capsys):
    arms = _arms_file(tmp_path / "run1.json", {"1": {"baseline": 95, "skill": 40}})
    copy = tmp_path / "copy.json"
    copy.write_text(json.dumps(json.loads(arms.read_text(encoding="utf-8")), indent=2, sort_keys=True),
                    encoding="utf-8")
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args([arms, copy], output=out))
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["runs"] == 1 and saved["items"][0]["reps"] == 1
    assert "counted once" in capsys.readouterr().err


def test_a_run_saved_again_by_another_process_counts_once(tmp_path, capsys):
    """Only the envelope differs: the same results with another run_id and dokimi_version are one run."""
    arms = _arms_file(tmp_path / "run1.json", {"1": {"baseline": 95, "skill": 40}})
    data = json.loads(arms.read_text(encoding="utf-8"))
    arms.write_text(json.dumps({"run_id": "first", "dokimi_version": "0.1.0", **data}), encoding="utf-8")
    again = tmp_path / "again.json"
    again.write_text(json.dumps({"run_id": "second", "dokimi_version": "0.2.0", **data}), encoding="utf-8")
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args([arms, again], output=out))
    assert json.loads(out.read_text(encoding="utf-8"))["runs"] == 1
    assert "counted once" in capsys.readouterr().err


def test_table_note_counts_the_unscored_items_per_arm_instead_of_listing_them():
    items = [(str(q), {"baseline": 40, "skill": None}) for q in range(1, 501)]
    table = format_table(headroom([_run(items)], min_reps=1))
    note = next(line for line in table.splitlines() if line.startswith("note:"))
    assert note.endswith("skill in 500 items") and "(" not in note


def test_floor_is_not_flagged_when_the_no_skill_arm_was_never_scored_on_the_item():
    # Item 1's baseline judge failed; the skill at 0 alone is not a floor. Item 2 is one.
    run = _run([("1", {"baseline": None, "skill": 0}), ("2", {"baseline": 0, "skill": 0})])
    assert _flags(headroom([run], min_reps=1)) == {"1": None, "2": FLOOR}


def test_an_empty_out_is_refused_with_exit_2_through_the_real_parser(tmp_path, capsys):
    path = _arms_file(tmp_path / "arms.json", {"1": {"baseline": 95, "skill": 95}})
    args = build_parser().parse_args(["eval", "headroom", str(path), "--out", ""])
    with refusal() as exc:
        args.func(args)
    assert exc.code == 2
    assert "not a file name" in exc.err


def _arms_file_with_text(path, questions, baseline="baseline"):
    """An arms.v1 file on disk: ``questions`` is ``[(question_id, question_text, baseline score)]``."""
    payload = {"baseline_arm": baseline,
               "answers": [{"question_id": qid, "question_text": text,
                            "arms": {baseline: {"answer": "x"}, "skill": {"answer": "x"}}}
                           for qid, text, _ in questions],
               "evaluations": [{"question_id": qid,
                                "scores": {baseline: {"aggregate": v}, "skill": {"aggregate": v}}}
                               for qid, _, v in questions]}
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_command_exits_2_when_two_inputs_give_one_id_different_question_text(tmp_path, capsys):
    # The first file's question 1 is a ceiling item, the second's is another question with no headroom:
    # pooled under id "1" they would average to a mid score, so the command refuses the pair.
    first = _arms_file_with_text(tmp_path / "a.json", [("1", "What is X?", 100)])
    second = _arms_file_with_text(tmp_path / "b.json", [("1", "What is Y?", 0)])
    with refusal() as exc:
        cmd_eval_headroom(_args([first, second]))
    assert exc.code == 2
    err = exc.err
    assert "question_id '1' has a different question text" in err and str(second) in err


def test_command_pools_partial_runs_that_share_ids_for_the_same_question(tmp_path, capsys):
    first = _arms_file_with_text(tmp_path / "a.json", [("1", "What is X?", 100), ("2", "What is Z?", 50)])
    second = _arms_file_with_text(tmp_path / "b.json", [("1", "What is X?", 100)])
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args([first, second], output=out))
    assert "Error" not in capsys.readouterr().err
    items = {i["question_id"]: i["reps"] for i in json.loads(out.read_text(encoding="utf-8"))["items"]}
    assert items == {"1": 2, "2": 1}  # id 1 pooled over both runs, id 2 kept from the partial one


def test_a_copy_with_an_integral_score_written_as_a_float_counts_once(tmp_path, capsys):
    arms = _arms_file(tmp_path / "run1.json", {"1": {"baseline": 95, "skill": 40}})
    copy = tmp_path / "copy.json"
    copy.write_text(arms.read_text(encoding="utf-8").replace('"aggregate": 95', '"aggregate": 95.0'), encoding="utf-8")
    assert copy.read_text(encoding="utf-8") != arms.read_text(encoding="utf-8")
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args([arms, copy], output=out))
    assert json.loads(out.read_text(encoding="utf-8"))["runs"] == 1
    assert "counted once" in capsys.readouterr().err


def test_canonical_digests_keep_booleans_and_strings_apart_from_numbers():
    from dokimi.commands.headroom import _canonical

    assert json.dumps(_canonical({"a": 1.0, "b": True, "c": "1.0", "d": [2.0, 2.5]}), sort_keys=True) == \
        '{"a": 1, "b": true, "c": "1.0", "d": [2, 2.5]}'


def _stamped_file(path, *, digest=None, reference=False, grounded=None, ground_truth=None):
    """An arms file with a ``skill`` arm; ``digest`` stamps its profile prompt, ``ground_truth`` its question."""
    skill = {"answer": "x", **({"metadata": {"profile_prompt_sha256": digest}} if digest else {})}
    question = {"question_id": "1", "question_text": "q", "arms": {"baseline": {"answer": "x"}, "skill": skill}}
    if ground_truth:
        question["ground_truth_chunk"] = ground_truth
    payload = {"baseline_arm": "baseline", "answers": [question],
               "evaluations": [{"question_id": "1", "scores": {"baseline": {"aggregate": 50},
                                                               "skill": {"aggregate": 50}}}]}
    if reference:
        payload["reference_scoring"] = {"scorer": "reference"}
    if grounded is not None:
        payload["grounded_questions"] = grounded
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_command_refuses_a_reference_scored_file_pooled_with_a_judged_one(tmp_path, capsys):
    judged = _stamped_file(tmp_path / "judged.json")
    rescored = _stamped_file(tmp_path / "rescored.json", reference=True)
    with refusal() as exc:
        cmd_eval_headroom(_args([judged, rescored]))
    assert exc.code == 2
    assert f"{rescored} was scored by the reference and {judged} by the judge" in exc.err


def test_command_refuses_a_profile_prompt_that_changed_under_the_same_arm_name(tmp_path, capsys):
    before = _stamped_file(tmp_path / "before.json", digest="a" * 64)
    after = _stamped_file(tmp_path / "after.json", digest="b" * 64)
    with refusal() as exc:
        cmd_eval_headroom(_args([before, after]))
    assert exc.code == 2
    assert "arm 'skill' ran with a different profile prompt" in exc.err


def test_command_pools_runs_whose_profile_prompt_digests_agree(tmp_path):
    one = _stamped_file(tmp_path / "one.json", digest="a" * 64)
    two = tmp_path / "two.json"  # another run: its own score, so the content is not the same run again
    two.write_text(one.read_text(encoding="utf-8").replace('"aggregate": 50', '"aggregate": 40'), encoding="utf-8")
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args([one, two], output=out))
    assert json.loads(out.read_text(encoding="utf-8"))["runs"] == 2


def test_command_refuses_a_grounded_question_judged_ungrounded_in_another_run(tmp_path, capsys):
    grounded = _stamped_file(tmp_path / "grounded.json", grounded=1, ground_truth="the chunk")
    ungrounded = _stamped_file(tmp_path / "ungrounded.json", grounded=0)
    with refusal() as exc:
        cmd_eval_headroom(_args([grounded, ungrounded]))
    assert exc.code == 2
    assert f"is ungrounded in {ungrounded} but grounded in {grounded}" in exc.err


def test_a_legacy_run_without_a_grounding_count_is_not_compared_for_grounding(tmp_path):
    grounded = _stamped_file(tmp_path / "grounded.json", grounded=1, ground_truth="the chunk")
    legacy = _stamped_file(tmp_path / "legacy.json")
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args([grounded, legacy], output=out))
    assert json.loads(out.read_text(encoding="utf-8"))["runs"] == 2


def test_a_mean_just_above_the_floor_is_not_shown_as_the_floor():
    # 30.00004 on 0-100 is 0.3000004: above a floor of 0.3, so unflagged, and shown with the digits that set it apart.
    run = _run([("1", {"baseline": 30.00004, "skill": 30.00004})])
    result = headroom([run], floor=0.3, min_reps=2)
    assert _flags(result) == {"1": None}
    assert "0.3000004" in format_table(result)


def test_the_minimum_positive_threshold_is_accepted_and_just_below_it_refused():
    check_thresholds(1e-6, 0.0, 1)
    check_thresholds(1.0, 1e-6, 1)
    with pytest.raises(ValueError, match="ceiling must be at least 1e-06"):
        check_thresholds(1e-7, 0.0, 1)
    with pytest.raises(ValueError, match="floor must be 0 or at least 1e-06"):
        check_thresholds(1.0, 5e-7, 1)


def test_command_exits_2_on_a_bare_record_list_instead_of_a_traceback(tmp_path, capsys):
    path = tmp_path / "bare.json"
    path.write_text(json.dumps([{"question_id": "1", "scores": {"baseline": {"aggregate": 100},
                                                                "skill": {"aggregate": 100}}}]), encoding="utf-8")
    with refusal() as exc:
        cmd_eval_headroom(_args([path]))
    assert exc.code == 2
    assert f"Error: {path}: expected a JSON object" in exc.err


@pytest.mark.parametrize(("metadata", "message"), [
    (["a"], "answer metadata must be a JSON object"),
    ("zz", "answer metadata must be a JSON object"),
    ({"treatments": 5}, "metadata.treatments must be a JSON array"),
])
def test_command_exits_2_when_an_answers_metadata_has_the_wrong_shape(tmp_path, capsys, metadata, message):
    path = _stamped_file(tmp_path / "run.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["answers"][0]["arms"]["skill"]["metadata"] = metadata
    path.write_text(json.dumps(data), encoding="utf-8")
    with refusal() as exc:
        cmd_eval_headroom(_args([path]))
    assert exc.code == 2
    assert f"Error: {path}: {message}" in exc.err


def test_command_refuses_a_profile_prompt_that_changes_between_two_questions_of_one_file(tmp_path, capsys):
    path = _arms_file(tmp_path / "run.json", {"1": {"baseline": 50, "skill": 50}, "2": {"baseline": 50, "skill": 50}})
    data = json.loads(path.read_text(encoding="utf-8"))
    for answer, digest in zip(data["answers"], ("a" * 64, "b" * 64), strict=True):
        answer["arms"]["skill"]["metadata"] = {"profile_prompt_sha256": digest}
    path.write_text(json.dumps(data), encoding="utf-8")
    with refusal() as exc:
        cmd_eval_headroom(_args([path]))
    assert exc.code == 2
    assert "arm 'skill' ran with a different profile prompt" in exc.err


def test_command_exits_1_when_the_payload_fails_the_artifact_schema(tmp_path, monkeypatch, capsys):
    from dokimi import artifacts

    def refuse(kind, data, path):
        raise artifacts.ArtifactValidationError("headroom.v1: items: refused by the schema")

    monkeypatch.setattr(artifacts, "save_artifact", refuse)
    path = _arms_file(tmp_path / "arms.json", {"1": {"baseline": 95}})
    with refusal() as exc:
        cmd_eval_headroom(_args([path], output=tmp_path / "headroom.json"))
    assert exc.code == 1
    assert "Error: headroom.v1: items: refused by the schema" in exc.err


def test_command_refuses_legacy_runs_without_a_top_level_arms_list_whose_arms_differ(tmp_path, capsys):
    one = _arms_file(tmp_path / "one.json", {"1": {"baseline": 100, "skill:a": 100}})
    two = _arms_file(tmp_path / "two.json", {"1": {"baseline": 50, "skill:b": 50}})
    with refusal() as exc:
        cmd_eval_headroom(_args([one, two]))
    assert exc.code == 2
    assert f"{two} is not a repetition of {one}" in exc.err


def test_command_pools_legacy_runs_without_a_top_level_arms_list_whose_arms_agree(tmp_path):
    one = _arms_file(tmp_path / "one.json", {"1": {"baseline": 100, "skill": 100}})
    two = _arms_file(tmp_path / "two.json", {"1": {"baseline": 50, "skill": 50}})
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args([one, two], output=out))
    assert json.loads(out.read_text(encoding="utf-8"))["runs"] == 2


def _reference_file(path, questions, scores, ungraded=0, digest=None):
    """An arms file rescored by ``eval score reference`` against ``questions``: a summary per run, as the real artifact has.
    ``digest`` is the ``questions_sha256`` stamp; a file scored before #356 has none."""
    data = json.loads(_arms_file(path, {"1": {"baseline": scores, "skill": scores}}).read_text(encoding="utf-8"))
    data["reference_scoring"] = {"scorer": "reference", "questions": questions,
                                 "summary": {"baseline": {"correct": int(scores >= 50)}},
                                 "ungraded_questions": ungraded}
    if digest is not None:
        data["reference_scoring"]["questions_sha256"] = digest
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_command_refuses_reference_scored_runs_graded_against_different_question_files(tmp_path, capsys):
    first = _reference_file(tmp_path / "first.json", "x1.json", 90)
    second = _reference_file(tmp_path / "second.json", "x2.json", 10)
    with refusal() as exc:
        cmd_eval_headroom(_args([first, second]))
    assert exc.code == 2
    assert f"{second} was scored by eval score reference against different grading than {first}" in exc.err


def test_command_pools_reference_scored_runs_that_share_their_grading_and_differ_in_tallies(tmp_path):
    first = _reference_file(tmp_path / "first.json", "x1.json", 90)
    second = _reference_file(tmp_path / "second.json", "x1.json", 10)
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args([first, second], output=out))
    assert json.loads(out.read_text(encoding="utf-8"))["runs"] == 2


def test_command_pools_reference_scored_runs_that_differ_only_in_ungraded_questions(tmp_path):
    first = _reference_file(tmp_path / "first.json", "x1.json", 90)
    second = _reference_file(tmp_path / "second.json", "x1.json", 10, ungraded=3)
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args([first, second], output=out))
    assert json.loads(out.read_text(encoding="utf-8"))["runs"] == 2


def test_command_checks_every_reference_scored_file_not_only_the_second(tmp_path, capsys):
    first = _reference_file(tmp_path / "first.json", "x1.json", 90)
    second = _reference_file(tmp_path / "second.json", "x1.json", 10)
    third = _reference_file(tmp_path / "third.json", "x2.json", 50)
    with refusal() as exc:
        cmd_eval_headroom(_args([first, second, third]))
    assert exc.code == 2
    assert f"{third} was scored by eval score reference against different grading than {first}" in exc.err


def test_command_refuses_reference_scorings_of_one_questions_path_whose_grading_was_edited(tmp_path, capsys):
    # docs/evaluating-treatments.md, Headroom: a questions file edited at the same path is not pooled (#356)
    first = _reference_file(tmp_path / "first.json", "x1.json", 90, digest="a" * 64)
    second = _reference_file(tmp_path / "second.json", "x1.json", 10, digest="b" * 64)
    with refusal() as exc:
        cmd_eval_headroom(_args([first, second]))
    assert exc.code == 2
    assert (f"{second} was scored by eval score reference against different grading than {first} (the questions "
            "file at that path held other grading: it was edited between the two scorings, or the path names "
            "another file)") in exc.err


def test_command_pools_reference_scorings_of_one_path_that_stamp_the_same_grading(tmp_path):
    first = _reference_file(tmp_path / "first.json", "x1.json", 90, digest="a" * 64)
    second = _reference_file(tmp_path / "second.json", "x1.json", 10, digest="a" * 64)
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args([first, second], output=out))
    assert json.loads(out.read_text(encoding="utf-8"))["runs"] == 2


def test_command_pools_a_digest_stamped_scoring_with_a_legacy_one_of_the_same_path(tmp_path):
    # a file scored before the stamp keeps the scorer and path check only (#356)
    first = _reference_file(tmp_path / "first.json", "x1.json", 90)
    second = _reference_file(tmp_path / "second.json", "x1.json", 10, digest="a" * 64)
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args([first, second], output=out))
    assert json.loads(out.read_text(encoding="utf-8"))["runs"] == 2


@pytest.mark.parametrize("legacy_at", [0, 1, 2])
def test_command_refuses_two_disagreeing_stamps_even_beside_a_legacy_scoring(tmp_path, legacy_at):
    # CHANGELOG fragment: exit 2 when two stamped inputs disagree; the legacy input gets the scorer and path check (#356)
    digests = ["a" * 64, "b" * 64]
    digests.insert(legacy_at, None)
    files = [_reference_file(tmp_path / f"run{i}.json", "x1.json", 50, digest=d) for i, d in enumerate(digests)]
    stamped = [f for f, d in zip(files, digests, strict=True) if d is not None]
    with refusal() as exc:
        cmd_eval_headroom(_args(files))
    assert exc.code == 2
    assert (f"{stamped[1]} was scored by eval score reference against different grading than {stamped[0]} "
            "(the questions file at that path held other grading") in exc.err


def test_command_refuses_a_legacy_scoring_of_another_path_beside_stamped_ones(tmp_path):
    # docs/evaluating-treatments.md, Headroom: a file scored before the stamp is checked on scorer and path (#356)
    first = _reference_file(tmp_path / "first.json", "x1.json", 90, digest="a" * 64)
    legacy = _reference_file(tmp_path / "legacy.json", "x2.json", 10)
    with refusal() as exc:
        cmd_eval_headroom(_args([first, legacy]))
    assert exc.code == 2
    assert f"{legacy} was scored by eval score reference against different grading than {first} (its scorer" in exc.err


def test_command_pools_reference_scorings_whose_block_is_not_an_object_as_the_base_did(tmp_path):
    # The schema leaves the block's shape open: a non-object one is compared as it is, with no digest (#356).
    files = [_reference_file(tmp_path / f"run{i}.json", "x1.json", score) for i, score in enumerate((90, 10))]
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        data["reference_scoring"] = "reference"
        path.write_text(json.dumps(data), encoding="utf-8")
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args(files, output=out))
    assert json.loads(out.read_text(encoding="utf-8"))["runs"] == 2


def test_command_names_the_path_not_an_edit_when_stamped_scorings_name_two_questions_files(tmp_path, capsys):
    first = _reference_file(tmp_path / "first.json", "x1.json", 90, digest="a" * 64)
    second = _reference_file(tmp_path / "second.json", "x2.json", 10, digest="b" * 64)
    with refusal() as exc:
        cmd_eval_headroom(_args([first, second]))
    assert exc.code == 2
    assert "(its scorer or questions file differ)" in exc.err and "edited" not in exc.err


@pytest.mark.parametrize("stamped_first", [False, True])
def test_command_counts_a_legacy_and_a_stamped_copy_of_one_run_once(tmp_path, capsys, stamped_first):
    # docs/evaluating-treatments.md, Headroom: a file holding the same content as an earlier one is one run (#356)
    legacy = _reference_file(tmp_path / "legacy.json", "x1.json", 90)
    stamped = _reference_file(tmp_path / "stamped.json", "x1.json", 90, digest="a" * 64)
    out = tmp_path / "headroom.json"
    cmd_eval_headroom(_args([stamped, legacy] if stamped_first else [legacy, stamped], output=out))
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["runs"] == 1 and written["inputs"] == [str(stamped)]
    assert f"skipped {legacy}: same content as {stamped}, counted once" in capsys.readouterr().err


def test_command_compares_the_stamp_of_a_copy_that_replaced_a_legacy_run(tmp_path):
    # The kept stamped copy carries its digest into the scoring check, which refuses another grading (#356).
    legacy = _reference_file(tmp_path / "legacy.json", "x1.json", 90)
    copy = _reference_file(tmp_path / "copy.json", "x1.json", 90, digest="a" * 64)
    other = _reference_file(tmp_path / "other.json", "x1.json", 10, digest="b" * 64)
    with refusal() as exc:
        cmd_eval_headroom(_args([legacy, copy, other]))
    assert exc.code == 2
    assert f"{other} was scored by eval score reference against different grading than {copy} (the questions" in exc.err


def test_command_refuses_copies_of_one_run_that_stamp_different_grading(tmp_path):
    # Same answers and scores, but graded against two versions of the file: two measurements, not one (#356).
    first = _reference_file(tmp_path / "first.json", "x1.json", 90, digest="a" * 64)
    second = _reference_file(tmp_path / "second.json", "x1.json", 90, digest="b" * 64)
    with refusal() as exc:
        cmd_eval_headroom(_args([first, second]))
    assert exc.code == 2
    assert f"{second} was scored by eval score reference against different grading than {first}" in exc.err


def test_a_baseline_a_hair_below_the_ceiling_at_any_score_precision_is_not_a_ceiling():
    # 89.99999999995 on 0-100 is exactly 5e-13 below 0.9; the reader keeps the score, so it is not a ceiling.
    run = _run([("1", {"baseline": 89.99999999995, "skill": 95})])
    result = headroom([run], min_reps=1)
    assert _flags(result) == {"1": None}
    assert _fmt(result["items"][0]["no_skill"]) == "0.899999999"


def test_arms_a_hair_above_zero_at_any_score_precision_are_not_the_floor():
    # 0.00000000005 on 0-100 is 5e-13 above a floor of 0 for every arm, so it is not the floor.
    run = _run([("1", {"baseline": 0.00000000005, "skill": 0.00000000005})])
    assert _flags(headroom([run], min_reps=1)) == {"1": None}


def test_command_refuses_legacy_runs_whose_empty_top_level_arms_list_hides_different_arms(tmp_path, capsys):
    one = _arms_file(tmp_path / "one.json", {"1": {"baseline": 100, "skill:a": 100}})
    two = _arms_file(tmp_path / "two.json", {"1": {"baseline": 50, "skill:b": 50}})
    for path in (one, two):
        data = json.loads(path.read_text(encoding="utf-8"))
        data["arms"] = []  # an empty list is absent to replicate_key, so the arms the records show must count
        path.write_text(json.dumps(data), encoding="utf-8")
    with refusal() as exc:
        cmd_eval_headroom(_args([one, two]))
    assert exc.code == 2
    assert f"{two} is not a repetition of {one}" in exc.err
