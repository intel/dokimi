# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`repo hits judge` across runs (#687): ``--max-usd`` counts what earlier runs of the judge spent on the batch, and
a pair judged before (in a cell the budget stopped, or a cell written) is not paid for again."""

from __future__ import annotations

import json
import math

import pytest

from dokimi import caching, llm
from dokimi.artifacts import load_artifact, schema_errors
from dokimi.repos import batch_ledger
from dokimi.repos.hits_judge import HITS_JUDGED
from repo_eval_fixture import cli_parser
from tests.cli_refusal import refusal
from tests.hits_judge_batch import CELLS, JUDGE, answer, batch, cell_dir, judge, put, reply

NONE, RAW = "guidance:none", "guidance:raw"
STATE_FILE = "hits_judge.json"  # under the batch's _eval/


@pytest.fixture(autouse=True)
def _no_response_cache(monkeypatch):
    monkeypatch.delenv(caching.RESPONSE_CACHE_ENV, raising=False)


def _run(capsys, fake: llm.FakeAdapter, *argv: str) -> tuple[int, dict]:
    """``repo hits judge --json`` on ``argv`` with the judge ``fake``; the exit code and the cli_output document."""
    args = cli_parser().parse_args(["repo", "hits", "judge", *argv, "--json"])
    with llm.use_adapter(fake), refusal() as outcome:
        args.func(args)
    captured = capsys.readouterr()
    assert captured.out, captured.err
    doc = json.loads(captured.out)
    assert schema_errors("cli_output.v1", doc) == []
    return outcome.code, doc


def _stopped_after_three(tmp_path, capsys):
    """A run stopped by --max-usd 1 at $0.40 a call: the third call starts at $0.80, so RAW's second pair is left."""
    out = batch(tmp_path)
    fake = judge()
    code, doc = _run(capsys, fake, str(out), "--judge", JUDGE, "--max-usd", "1")
    assert (code, len(fake.requests), doc["data"]["budget_stopped"]) == (3, 3, [cell_dir(out, RAW).name])
    return out


def test_a_rerun_under_the_same_cap_starts_from_what_the_stopped_run_spent(tmp_path, capsys):
    out = _stopped_after_three(tmp_path, capsys)
    fake = judge()
    code, doc = _run(capsys, fake, str(out), "--judge", JUDGE, "--max-usd", "1")
    assert (code, len(fake.requests)) == (3, 0)  # $1.20 of the cap was spent before: no call starts
    assert (doc["status"], doc["reason"]) == ("budget_stopped", (
        "--max-usd spent, counting $1.2000 that earlier runs of this judge spent on the batch: pass a higher "
        "--max-usd, or remove _eval/hits_judge.json to start the cap again (the labels kept there go with it)"))
    assert (doc["cost"]["spent_usd"], doc["cost"]["remaining_usd"]) == (0.0, 0.0)
    assert math.isclose(doc["data"]["earlier_spent_usd"], 1.2)


def test_a_raised_cap_pays_only_for_the_pair_the_stop_left(tmp_path, capsys):
    out = _stopped_after_three(tmp_path, capsys)
    fake = judge()
    code, doc = _run(capsys, fake, str(out), "--judge", JUDGE, "--max-usd", "2")
    assert (code, len(fake.requests), doc["data"]["reused"]) == (0, 1, 3)  # RAW's second pair alone, at $1.20
    assert '"text": "operator: unrelated"' in llm.prompt_text(fake.requests[0])
    raw = load_artifact("repo_hits_judged", cell_dir(out, RAW) / HITS_JUDGED)
    assert [(p["label"], p["reason"]) for p in raw["pairs"]] == [("same point", "the judge read same point"),
                                                                 ("unrelated", "the judge read unrelated")]
    assert (raw["recall_judged"], doc["cost"]["remaining_usd"]) == (0.5, 0.4)  # $2 - $1.20 before - $0.40 now


def test_a_finished_batch_judged_again_makes_no_call_and_writes_the_same_labels(tmp_path, capsys):
    out = batch(tmp_path)
    assert _run(capsys, judge(), str(out), "--judge", JUDGE)[0] == 0
    before = {arm: load_artifact("repo_hits_judged", cell_dir(out, arm) / HITS_JUDGED)["pairs"] for arm in (NONE, RAW)}
    fake = judge()
    code, doc = _run(capsys, fake, str(out), "--judge", JUDGE)
    assert (code, len(fake.requests), doc["data"]["reused"], doc["data"]["written"]) == (0, 0, 4, 2)
    assert {arm: load_artifact("repo_hits_judged", cell_dir(out, arm) / HITS_JUDGED)["pairs"]
            for arm in (NONE, RAW)} == before


def test_a_pair_whose_full_text_changed_since_it_was_judged_is_judged_again(tmp_path, capsys):
    out = batch(tmp_path)
    assert _run(capsys, judge(), str(out), "--judge", JUDGE)[0] == 0
    # the rule is in the judge's prompt but not in the grade: the pair keeps its identity, its text is another
    put(out, RAW, answer(CELLS[RAW], rules=("correctness", "correctness")))
    fake = judge()
    code, doc = _run(capsys, fake, str(out), "--judge", JUDGE)
    assert (code, len(fake.requests), doc["data"]["reused"]) == (0, 2, 2)


def test_a_stop_in_a_cell_whose_earlier_file_goes_keeps_the_labels_that_file_held(tmp_path, capsys):
    out = batch(tmp_path)
    assert _run(capsys, judge(), str(out), "--judge", JUDGE)[0] == 0  # $1.60
    put(out, RAW, answer(CELLS[RAW], rules=("", "correctness")))  # RAW's second pair is asked again
    args = cli_parser().parse_args(["repo", "hits", "judge", str(out), "--judge", JUDGE, "--max-usd", "1.6"])
    with llm.use_adapter(judge()) as fake, refusal() as outcome:
        args.func(args)
    assert (outcome.code, len(fake.requests)) == (3, 0)  # NONE's and RAW's first pair taken, the cap spent before
    assert not (cell_dir(out, RAW) / HITS_JUDGED).exists()
    assert ("the pairs judged so far are kept in _eval/hits_judge.json: a rerun with this judge does not ask them "
            "again, and its --max-usd counts what every run of this judge on the batch spent") in capsys.readouterr().out.splitlines()
    fake = judge()
    code, doc = _run(capsys, fake, str(out), "--judge", JUDGE)
    assert (code, len(fake.requests), doc["data"]["reused"]) == (0, 1, 3)  # RAW's first pair from the removed file


def test_a_stop_on_a_cell_s_first_pair_keeps_the_earlier_label_of_the_pair_after_it(tmp_path, capsys):
    out = batch(tmp_path)
    assert _run(capsys, judge(), str(out), "--judge", JUDGE)[0] == 0  # $1.60
    put(out, RAW, answer(CELLS[RAW], rules=("correctness", "")))  # RAW's first pair is asked again
    assert _run(capsys, judge(), str(out), "--judge", JUDGE, "--max-usd", "1.6")[0] == 3  # stops on it
    assert not (cell_dir(out, RAW) / HITS_JUDGED).exists()
    fake = judge()
    code, doc = _run(capsys, fake, str(out), "--judge", JUDGE)
    assert (code, len(fake.requests), doc["data"]["reused"]) == (0, 1, 3)  # RAW's second pair was never reached


def test_a_kept_label_outside_the_three_is_asked_again_not_counted(tmp_path, capsys):
    out = _stopped_after_three(tmp_path, capsys)
    state = out / "_eval" / STATE_FILE
    kept = json.loads(state.read_text())
    kept["judges"][JUDGE]["pending"][cell_dir(out, RAW).name][0]["label"] = "Same point"  # a hand edit
    state.write_text(json.dumps(kept))
    fake = judge()
    code, doc = _run(capsys, fake, str(out), "--judge", JUDGE, "--max-usd", "2.1")
    assert (code, len(fake.requests), doc["data"]["reused"]) == (0, 2, 2)  # RAW's both pairs, NONE's taken
    raw = load_artifact("repo_hits_judged", cell_dir(out, RAW) / HITS_JUDGED)
    assert [p["label"] for p in raw["pairs"]] == ["same point", "unrelated"]


@pytest.mark.parametrize("sha", [[], {}, None])
def test_a_kept_record_whose_hash_is_not_a_string_is_dropped_and_the_stop_keeps_its_exit(tmp_path, capsys, sha):
    out = _stopped_after_three(tmp_path, capsys)
    state = out / "_eval" / STATE_FILE
    kept = json.loads(state.read_text())
    kept["judges"][JUDGE]["pending"][cell_dir(out, RAW).name][0]["prompt_sha256"] = sha  # a hand edit
    state.write_text(json.dumps(kept))
    fake = judge()
    code, doc = _run(capsys, fake, str(out), "--judge", JUDGE, "--max-usd", "1")  # the cap was spent: a stop
    assert (code, len(fake.requests), doc["data"]["reused"], doc["status"]) == (3, 0, 2, "budget_stopped")
    fake = judge()
    code, doc = _run(capsys, fake, str(out), "--judge", JUDGE, "--max-usd", "2.1")
    assert (code, len(fake.requests), doc["data"]["reused"]) == (0, 2, 2)  # RAW's both pairs asked again


def test_another_judge_neither_reuses_the_labels_nor_counts_the_spend(tmp_path, capsys):
    out = _stopped_after_three(tmp_path, capsys)
    fake = judge()
    code, doc = _run(capsys, fake, str(out), "--judge", "openai/gpt-5.1", "--max-usd", "1")
    assert (code, len(fake.requests), doc["data"]["reused"], doc["data"]["earlier_spent_usd"]) == (3, 3, 0, 0.0)


def test_a_judge_run_again_after_another_takes_its_labels_back_with_no_call(tmp_path, capsys):
    out = batch(tmp_path)
    assert _run(capsys, judge(), str(out), "--judge", JUDGE)[0] == 0  # $1.60
    assert _run(capsys, judge(), str(out), "--judge", "openai/gpt-5.1")[0] == 0  # replaces both cells' files
    fake = judge()
    code, doc = _run(capsys, fake, str(out), "--judge", JUDGE, "--max-usd", "1.6")  # the cap A has spent
    assert (code, len(fake.requests), doc["data"]["reused"], doc["data"]["written"]) == (0, 0, 4, 2)
    raw = load_artifact("repo_hits_judged", cell_dir(out, RAW) / HITS_JUDGED)
    assert (raw["judge"]["provider"], [p["label"] for p in raw["pairs"]]) == ("anthropic", ["same point", "unrelated"])
    fake = judge()  # and the other judge's labels, replaced now, are kept for it the same way
    assert _run(capsys, fake, str(out), "--judge", "openai/gpt-5.1")[0] == 0
    assert len(fake.requests) == 0


def test_a_budget_stop_that_removes_another_judge_s_file_keeps_its_labels_for_that_judge(tmp_path, capsys):
    out = batch(tmp_path)
    assert _run(capsys, judge(), str(out), "--judge", "openai/gpt-5.1")[0] == 0
    code, doc = _run(capsys, judge(), str(out), "--judge", JUDGE, "--max-usd", "1")  # stops in RAW
    assert (code, doc["data"]["budget_stopped"]) == (3, [cell_dir(out, RAW).name])
    assert not (cell_dir(out, RAW) / HITS_JUDGED).exists()
    fake = judge()
    assert _run(capsys, fake, str(out), "--judge", "openai/gpt-5.1")[0] == 0
    assert len(fake.requests) == 0


@pytest.mark.parametrize("writer", [JUDGE, "openai/gpt-5.1"])
def test_a_cell_regraded_out_and_back_takes_the_labels_of_its_removed_file_with_no_call(tmp_path, capsys, writer):
    out = batch(tmp_path)
    assert _run(capsys, judge(), str(out), "--judge", writer)[0] == 0  # $1.60
    result = cell_dir(out, NONE) / "result.json"
    graded = result.read_text()
    failed = json.loads(graded)
    failed["grade"]["status"] = "grader_failure"
    result.write_text(json.dumps(failed))
    code, doc = _run(capsys, judge(), str(out), "--judge", JUDGE)  # removes NONE's file
    assert (code, doc["data"]["stale_removed"]) == (0, [cell_dir(out, NONE).name])
    result.write_text(graded)  # the grade comes back with the same texts
    fake = judge()
    code, doc = _run(capsys, fake, str(out), "--judge", writer, "--max-usd", "1.6")  # the cap it has spent
    assert (code, len(fake.requests), doc["data"]["reused"], doc["data"]["written"]) == (0, 0, 4, 2)


def test_earlier_calls_with_no_known_price_stop_a_capped_rerun_before_any_call(tmp_path, capsys):
    out = batch(tmp_path)
    assert _run(capsys, judge(None), str(out), "--judge", JUDGE, "--max-usd", "1")[0] == 3  # one unpriced call
    fake = judge()
    code, doc = _run(capsys, fake, str(out), "--judge", JUDGE, "--max-usd", "1")
    assert (code, len(fake.requests)) == (3, 0)
    assert doc["reason"] == ("earlier runs of this judge made 1 call(s) with no known price, so --max-usd cannot be "
                             "enforced. Drop --max-usd to run unmetered, or remove _eval/hits_judge.json to "
                             "start the cap again (the labels kept there go with it)")
    assert doc["cost"]["remaining_usd"] is None


@pytest.mark.parametrize("text", ["{", '{"judges": {"anthropic/claude-opus-5-5": {"spent_usd": NaN}}}',
                                  '{"judges": {"anthropic/claude-opus-5-5": {"spent_usd": -1}}}',
                                  '{"judges": {"anthropic/claude-opus-5-5": null}}',
                                  '{"judges": {"anthropic/claude-opus-5-5": {"calls": 3, "unpriced": 0}}}'])
def test_a_spend_record_that_cannot_be_read_refuses_a_capped_run_before_any_call(tmp_path, capsys, text):
    out = batch(tmp_path)
    (out / "_eval" / STATE_FILE).write_text(text)
    fake = judge()
    code, doc = _run(capsys, fake, str(out), "--judge", JUDGE, "--max-usd", "1")
    assert (code, len(fake.requests), doc["status"]) == (2, 0, "failed")
    assert str(out / "_eval" / STATE_FILE) in doc["reason"] and "remove it to start the cap again" in doc["reason"]
    code, doc = _run(capsys, fake, str(out), "--judge", JUDGE)  # no cap to enforce: the run replaces it
    assert (code, len(fake.requests)) == (0, 4)
    assert json.loads((out / "_eval" / STATE_FILE).read_text())["judges"][JUDGE]["spent_usd"] == pytest.approx(1.6)


def test_a_crash_mid_cell_keeps_the_spend_and_the_pairs_paid_before_it(tmp_path, capsys):
    out = batch(tmp_path)
    calls = []

    def crash_on_the_fourth(request):
        calls.append(request)
        if len(calls) == 4:
            raise KeyboardInterrupt
        return reply(request)

    args = cli_parser().parse_args(["repo", "hits", "judge", str(out), "--judge", JUDGE, "--max-usd", "1.5"])
    fake = judge()
    fake.respond = crash_on_the_fourth
    with llm.use_adapter(fake), pytest.raises(KeyboardInterrupt):
        args.func(args)
    assert not (cell_dir(out, RAW) / HITS_JUDGED).exists()
    fake = judge()
    code, doc = _run(capsys, fake, str(out), "--judge", JUDGE, "--max-usd", "1.5")
    assert (code, len(fake.requests), doc["data"]["reused"]) == (0, 1, 3)  # $1.20 before, the fourth starts there
    assert math.isclose(doc["data"]["earlier_spent_usd"], 1.2)


def test_a_crash_in_a_pair_s_redraw_keeps_the_spend_of_its_paid_first_draw(tmp_path, capsys):
    out = batch(tmp_path)
    calls = []

    def unparsed_then_crash(request):
        calls.append(request)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return "no label here"

    args = cli_parser().parse_args(["repo", "hits", "judge", str(out), "--judge", JUDGE, "--max-usd", "1"])
    fake = judge()
    fake.respond = unparsed_then_crash
    with llm.use_adapter(fake), pytest.raises(KeyboardInterrupt):
        args.func(args)
    code, doc = _run(capsys, judge(), str(out), "--judge", JUDGE, "--max-usd", "1")
    assert math.isclose(doc["data"]["earlier_spent_usd"], 0.4)  # the first draw, paid before the redraw crashed
    assert (code, doc["data"]["budget_stopped"]) == (3, [cell_dir(out, RAW).name])


def test_a_spend_that_cannot_be_saved_stops_the_run_after_the_call_it_paid(tmp_path, capsys, monkeypatch):
    out = batch(tmp_path)

    def no_room(path, doc):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("dokimi.repos.batch_ledger.write_json", no_room)
    fake = judge()
    fake.respond = lambda request: "no label here"  # each draw unparsed: a redraw would be the next paid call
    code, doc = _run(capsys, fake, str(out), "--judge", JUDGE, "--max-usd", "1")
    assert (code, len(fake.requests), doc["status"]) == (2, 1, "failed")  # no redraw after a spend not saved
    assert doc["reason"].startswith(f"cannot write {out / '_eval' / STATE_FILE}: No space left on device")


def test_a_spend_save_that_fails_once_stops_the_run_and_is_not_a_failed_judge_call(tmp_path, capsys, monkeypatch):
    out = batch(tmp_path)
    write_json, failed = batch_ledger.write_json, []

    def no_room_once(path, doc):
        if not failed:
            failed.append(path)
            raise OSError(28, "No space left on device")
        write_json(path, doc)

    monkeypatch.setattr("dokimi.repos.batch_ledger.write_json", no_room_once)
    fake = judge()
    code, doc = _run(capsys, fake, str(out), "--judge", JUDGE)
    assert (code, len(fake.requests), doc["status"]) == (2, 1, "failed")  # the save after the pair would work
    assert not (cell_dir(out, NONE) / HITS_JUDGED).exists()


def test_dry_run_counts_only_the_pairs_not_judged_before(tmp_path, capsys, monkeypatch):
    out = _stopped_after_three(tmp_path, capsys)
    monkeypatch.setattr("dokimi.llm_pricing.list_cost_usd", lambda *a: 0.25)
    code, doc = _run(capsys, judge(), str(out), "--judge", JUDGE, "--dry-run")
    assert (code, doc["data"]["pairs"], doc["data"]["to_judge"], doc["data"]["estimated_usd"]) == (0, 4, 1, 0.25)
