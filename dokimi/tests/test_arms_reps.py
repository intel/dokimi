# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``arms run --reps N``: per-question paired deltas pooled over reps, a noise floor, and no verdict from one run."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from dokimi.artifacts import validate_artifact
from dokimi.eval.arms_reps import DIFFERS, INCONCLUSIVE, NOT_SIGNIFICANT, WITHIN_NOISE, pool_reps
from dokimi.report.arms_report import ONE_RUN, render_arms_report
from dokimi.report.arms_reps_report import render_arms_reps_report
from tests.calibration_units import reps_test

QIDS = [f"q{i}" for i in range(10)]


def _output(docs_minus_baseline, baseline=50.0, arms=("baseline", "docs")):
    """One arms.v1 run: per question, the baseline scores *baseline* and docs that plus its delta."""
    evaluations = [
        {"question_id": q, "scores": {"baseline": {"aggregate": baseline}, "docs": {"aggregate": baseline + d}}}
        for q, d in zip(QIDS, docs_minus_baseline, strict=True)
    ]
    return {"arms": list(arms), "answers": [], "evaluations": evaluations, "judge_model": "j", "judge_provider": "anthropic"}


# The evidence: one run put docs 5.6 points down at p < 0.05, the next two only -0.5 and -2.0.
REP1 = [-6, -5, -6, -5, -6, -5, -6, -5, -6, -6]  # mean -5.6: alone, every question moved down
REP2 = [3, -4, 2, -3, 1, -2, 2, -3, 1, -2]  # mean -0.5
REP3 = [-4, 1, -3, 2, -4, 0, -3, 1, -4, -6]  # mean -2.0


def test_one_rep_alone_reads_significant_but_the_pooled_reps_do_not():
    from dokimi.eval.stats import paired_test

    alone = paired_test([50 + d for d in REP1], [50.0] * 10)
    assert alone["significant"] is True  # what a single run's report used to call "yes"

    pooled = pool_reps([_output(REP1), _output(REP2), _output(REP3)], baseline_arm="baseline")
    docs = pooled["comparisons"]["docs"]
    assert docs["per_rep_delta"] == [-5.6, -0.5, -2.0]
    assert docs["noise_floor"] == 5.1  # the spread of the reps: -0.5 - (-5.6)
    assert docs["test"]["delta_mean"] == pytest.approx(-2.7, abs=0.01)
    assert docs["verdict"] == WITHIN_NOISE
    assert docs["verdict"] != DIFFERS


def test_a_steady_effect_over_the_reps_differs():
    reps = [_output([10 + (i % 3) for i in range(10)]),
            _output([9 + (i % 2) for i in range(10)]),
            _output([11 - (i % 2) for i in range(10)])]
    pooled = pool_reps(reps, baseline_arm="baseline")
    docs = pooled["comparisons"]["docs"]
    assert docs["rep_sign_agreement"] is True
    assert docs["question_agreement"] == 1.0
    assert docs["noise_floor"] < abs(docs["test"]["delta_mean"])
    assert docs["test"]["n"] == 10  # the question is the unit, not question x rep (30)
    assert docs["test"]["ci_lo"] > 0
    assert docs["test"]["significant_adjusted"] is True
    assert docs["verdict"] == DIFFERS
    assert pooled["per_arm"]["baseline"] == {"per_rep_mean": [50.0, 50.0, 50.0], "mean": 50.0}


def test_no_effect_is_not_significant():
    flat = [1, -1, 1, -1, 1, -1, 1, -1, 1, -1]
    pooled = pool_reps([_output(flat), _output(flat)], baseline_arm="baseline")
    docs = pooled["comparisons"]["docs"]
    assert docs["noise_floor"] == 0.0
    assert docs["question_agreement"] == 1.0
    assert docs["verdict"] in (NOT_SIGNIFICANT, WITHIN_NOISE, INCONCLUSIVE)
    assert docs["verdict"] != DIFFERS


def test_one_rep_has_no_verdict_and_no_floor():
    pooled = pool_reps([_output(REP1)], baseline_arm="baseline")
    docs = pooled["comparisons"]["docs"]
    assert docs["verdict"] == INCONCLUSIVE
    assert docs["noise_floor"] is None and docs["rep_sign_agreement"] is None
    assert all(q["agree"] is None for q in docs["questions"])


def test_per_question_agreement_and_unscored_cells():
    a = _output([5] * 10)
    b = _output([5, -5] + [5] * 8)
    b["evaluations"][9]["scores"]["docs"] = {"aggregate": None, "error": "judge failed"}  # left out, not a 0
    docs = pool_reps([a, b], baseline_arm="baseline")["comparisons"]["docs"]
    by_id = {q["question_id"]: q for q in docs["questions"]}
    assert by_id["q1"] == {"question_id": "q1", "reps": 2, "deltas": [5.0, -5.0], "delta_mean": 0.0, "agree": False}
    assert by_id["q9"]["reps"] == 1 and by_id["q9"]["agree"] is None
    assert docs["question_agreement"] == pytest.approx(8 / 9, abs=1e-4)


def test_pooled_artifact_validates_and_renders():
    pooled = pool_reps([_output(REP1), _output(REP2), _output(REP3)], baseline_arm="baseline")
    doc = {"schema_version": "arms_reps.v1", "library_name": "p", **pooled, "inputs": ["a.rep1.json"]}
    validate_artifact("arms_reps", json.loads(json.dumps(doc)))
    text = render_arms_reps_report(doc)
    assert "| `docs` | -5.6 | -0.5 | -2.0 | 5.1 |" in text
    assert "**within noise**" in text


def _one_run_with(significant_adjusted):
    sig = {"n": 10, "delta_mean": -5.6, "ci_lo": -6.0, "ci_hi": -5.0, "p": 0.002, "p_adjusted": 0.002,
           "significant": significant_adjusted, "significant_adjusted": significant_adjusted, "correction": "holm"}
    return {"library_name": "p", "arms": ["baseline", "docs"], "baseline_arm": "baseline", "answers": [],
            "summary": {"per_arm": {"baseline": {"avg_aggregate": 50.0, "n": 10},
                                    "docs": {"avg_aggregate": 44.4, "n": 10, "delta_vs_baseline": -5.6,
                                             "significance": sig}}}}


@pytest.mark.parametrize("verdict", [True, False])
def test_a_single_run_report_gives_no_significance_verdict(verdict):
    text = render_arms_report(_one_run_with(verdict))
    row = next(line for line in text.splitlines() if line.startswith("| `docs` |") and "0.002" in line)
    assert row.endswith(f"| {ONE_RUN} | 10 |")
    assert "| yes |" not in text and "| no |" not in text
    assert "--reps N" in text


def test_the_one_run_note_does_not_promise_p_below_005_on_every_row():
    # `1 run` also shows on a row with p 0.9, so the note must not say it stands where p < 0.05 could be claimed
    text = render_arms_report(_one_run_with(False))
    assert f"reads `{ONE_RUN}` instead of yes or no" in text
    assert "could be claimed" not in text


def test_a_single_run_without_a_p_keeps_the_dash():
    from dokimi.report import fmt

    row = next(line for line in render_arms_report(_one_run_with(None)).splitlines()
               if line.startswith("| `docs` |") and "0.002" in line)
    assert row.endswith(f"| {fmt.DASH} | 10 |")


# ---- the command ---------------------------------------------------------------------------------


def _stub_run(monkeypatch, scripted, judge=None, run_hook=None):
    """``arms run`` with no model: prepare returns a runner holding a seed, each run returns the next scripted rep."""
    import dokimi.eval.arms_run as arms_run
    from dokimi.commands import arms as arms_cmd

    runner = SimpleNamespace(seed=7, judge_context_mode="arm", judge_context=None, arm_names=["baseline", "docs"], model="m")
    seeds = []
    outputs = iter(scripted)

    def run(prepared, config, questions, on_partial=None):
        seeds.append(prepared.runner.seed)
        if run_hook:
            run_hook(prepared)
        return next(outputs)

    monkeypatch.setattr(arms_cmd, "_load_questions", lambda path: [{"id": q, "question": "?"} for q in QIDS])
    monkeypatch.setattr(arms_run, "prepare_arms", lambda *a, **k: SimpleNamespace(runner=runner, judge=judge))
    monkeypatch.setattr(arms_run, "run_prepared", run)
    return runner, seeds


def _args(tmp_path, *extra):
    from dokimi.cli import build_parser

    return build_parser().parse_args([
        "arms", "run", "--product", "p", "--questions", "q.json", "--arm", "baseline,docs", "--judge",
        "--out-dir", str(tmp_path / "run"), "--out", str(tmp_path / "arms.json"), "--out-md", str(tmp_path / "arms.md"),
        *extra])


def test_reps_saves_each_rep_and_the_pooled_comparison(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("DOKIMI_RESPONSE_CACHE", raising=False)
    runner, seeds = _stub_run(monkeypatch, [_output(REP1), _output(REP2), _output(REP3)])
    args = _args(tmp_path, "--reps", "3")
    args.func(args)

    assert seeds == [7, 8, 9]  # a pinned seed would sample the same answers every rep
    assert runner.seed == 7
    run = tmp_path / "run"
    for k in (1, 2, 3):
        rep = json.loads((run / f"arms.v1.rep{k}.json").read_text("utf-8"))
        assert rep["schema_version"] == "arms.v1"
        assert (run / f"arms.v1.rep{k}.md").is_file()
    pooled = json.loads((tmp_path / "arms.json").read_text("utf-8"))  # the copy of the run's arms_reps.v1.json
    assert pooled == json.loads((run / "arms_reps.v1.json").read_text("utf-8"))
    assert pooled["schema_version"] == "arms_reps.v1"
    assert pooled["reps"] == 3
    assert pooled["inputs"] == [str(run / f"arms.v1.rep{k}.json") for k in (1, 2, 3)]
    assert pooled["comparisons"]["docs"]["verdict"] == WITHIN_NOISE
    assert "within noise" in (tmp_path / "arms.md").read_text("utf-8")
    assert "within noise" in capsys.readouterr().out


def test_reps_one_keeps_the_plain_arms_file(monkeypatch, tmp_path):
    _, seeds = _stub_run(monkeypatch, [_output(REP1)])
    args = _args(tmp_path)
    args.func(args)
    assert seeds == [7]
    assert json.loads((tmp_path / "arms.json").read_text("utf-8"))["schema_version"] == "arms.v1"
    assert sorted(p.name for p in (tmp_path / "run").glob("arms*")) == ["arms.v1.json", "arms.v1.md"]


def test_reps_refused_while_the_response_cache_would_replay_them(monkeypatch, tmp_path):
    from dokimi.utils import InputError

    monkeypatch.setenv("DOKIMI_RESPONSE_CACHE", str(tmp_path / "cache"))
    _, seeds = _stub_run(monkeypatch, [])
    args = _args(tmp_path, "--reps", "2")
    with pytest.raises(InputError, match="DOKIMI_RESPONSE_CACHE"):
        args.func(args)
    assert seeds == []  # refused before any answer is paid for


def test_a_stopped_rep_is_saved_and_nothing_is_pooled(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("DOKIMI_RESPONSE_CACHE", raising=False)
    stopped = {**_output(REP2), "terminated": {"reason": "quota", "questions_requested": 10, "questions_recorded": 4}}
    _stub_run(monkeypatch, [_output(REP1), stopped, _output(REP3)])
    args = _args(tmp_path, "--reps", "3")
    with pytest.raises(SystemExit) as exc:
        args.func(args)
    assert exc.value.code == 1
    run = tmp_path / "run"
    assert (run / "arms.v1.rep1.json").is_file() and (run / "arms.v1.rep2.json").is_file()
    assert not (run / "arms.v1.rep3.json").exists()
    assert not (run / "arms_reps.v1.json").exists() and not (tmp_path / "arms.json").exists()
    assert "not pooled" in capsys.readouterr().err


# ---- edges the pooling must hold --------------------------------------------------------------------


def _unscored(output, arm):
    """*output* with every *arm* cell left unscored (a judge that failed on all of them)."""
    for ev in output["evaluations"]:
        ev["scores"][arm] = {"aggregate": None, "error": "judge failed"}
    return output


def test_a_rep_with_no_scored_treatment_has_no_floor_and_no_verdict():
    steady = [10] * 10
    pooled = pool_reps([_output(steady), _unscored(_output(steady), "docs")], baseline_arm="baseline")
    docs = pooled["comparisons"]["docs"]
    assert docs["per_rep_delta"] == [10.0, None]
    assert docs["noise_floor"] is None and docs["rep_sign_agreement"] is None
    assert docs["test"]["significant_adjusted"] is True  # one rep alone rejects, but it cannot be told from noise
    assert docs["verdict"] == INCONCLUSIVE  # one measured rep gives no spread to compare with
    assert pooled["per_arm"]["docs"] == {"per_rep_mean": [60.0, None], "mean": 60.0}
    assert set(pooled["comparisons"]) == {"docs"}  # the baseline is never compared with itself


def test_a_question_without_a_baseline_score_is_not_paired():
    rep = _output([10] * 10)
    rep["evaluations"][0]["scores"]["baseline"] = {"aggregate": None, "error": "judge failed"}
    docs = pool_reps([rep, _output([10] * 10)], baseline_arm="baseline")["comparisons"]["docs"]
    by_id = {q["question_id"]: q for q in docs["questions"]}
    assert by_id["q0"]["reps"] == 1
    assert by_id["q1"]["reps"] == 2


def test_deltas_are_rounded_to_two_places():
    rep = _output([1, 0, 0, 0, 0, 0, 0, 0, 0, 0])
    rep["evaluations"][0]["scores"]["docs"] = {"aggregate": 50 + 1 / 3}
    docs = pool_reps([rep], baseline_arm="baseline")["comparisons"]["docs"]
    assert docs["questions"][0]["deltas"] == [0.33]
    assert docs["per_rep_delta"] == [0.03]


def test_too_few_changed_questions_is_inconclusive_however_steady():
    qids = ["a", "b", "c"]
    rep = {"arms": ["baseline", "docs"], "evaluations": [
        {"question_id": q, "scores": {"baseline": {"aggregate": 50.0}, "docs": {"aggregate": 60.0}}} for q in qids]}
    docs = pool_reps([rep, rep], baseline_arm="baseline")["comparisons"]["docs"]
    assert docs["noise_floor"] == 0.0 and docs["rep_sign_agreement"] is True
    assert docs["test"]["significant_adjusted"] is None  # 3 questions cannot reach p < 0.05
    assert docs["verdict"] == INCONCLUSIVE


def test_p_is_corrected_unrounded_and_rounded_once_after():
    three = ("baseline", "docs", "mcp")

    def rep():
        out = _output([10] * 10, arms=three)
        for ev in out["evaluations"]:
            ev["scores"]["mcp"] = {"aggregate": 60.0}
        return out

    pooled = pool_reps([rep(), rep()], baseline_arm="baseline")
    test = pooled["comparisons"]["docs"]["test"]
    assert test["p"] == 0.002  # 2 / 1024, rounded for display
    assert test["p_adjusted"] == 0.0039  # holm x2 of the exact 2 / 1024, not of the rounded 0.002 (0.004)


def test_an_arm_with_too_few_pairs_has_no_test_and_the_others_are_still_corrected():
    three = ("baseline", "docs", "mcp")
    out = _output([10] * 10, arms=three)
    for i, ev in enumerate(out["evaluations"]):
        ev["scores"]["mcp"] = {"aggregate": 60.0} if i == 0 else {"aggregate": None, "error": "x"}
    pooled = pool_reps([out, out], baseline_arm="baseline")
    assert pooled["comparisons"]["mcp"]["test"] is None
    assert pooled["comparisons"]["mcp"]["verdict"] == INCONCLUSIVE
    assert pooled["comparisons"]["docs"]["test"]["correction"] == "holm"
    assert pooled["comparisons"]["docs"]["test"]["p"] == 0.002


def test_the_report_names_each_rep_and_shows_agreement_as_a_share():
    pooled = pool_reps([_output(REP1), _output(REP2), _output(REP3)], baseline_arm="baseline")
    text = render_arms_reps_report({**pooled, "library_name": "p"})
    assert "| Arm | rep 1 | rep 2 | rep 3 | mean |" in text
    assert "| Arm | Δ rep 1 | Δ rep 2 | Δ rep 3 |" in text
    row = next(line for line in text.splitlines() if line.startswith("| `docs` | -5.6"))
    share = f"{pooled['comparisons']['docs']['question_agreement']:.0%}"
    assert f"| yes | {share} |" in row


def test_the_console_lines_of_a_pooled_comparison(capsys):
    from dokimi.commands.arms_reps import print_pooled

    print_pooled({"baseline_arm": "baseline", "reps": 2, "comparisons": {
        "docs": {"test": {"delta_mean": -2.71}, "noise_floor": 5.12, "verdict": WITHIN_NOISE},
        "mcp": {"test": None, "noise_floor": None, "verdict": INCONCLUSIVE}}})
    out = capsys.readouterr().out
    assert "Paired delta vs baseline over 2 repetitions:" in out
    assert f"  {'docs':<24} -2.7 (noise floor 5.1): within noise" in out
    assert f"  {'mcp':<24} n/a (noise floor n/a): inconclusive" in out


def test_an_out_that_cannot_be_named_is_refused_before_any_rep(monkeypatch, tmp_path):
    from dokimi.commands import arms as arms_cmd
    from dokimi.utils import InputError

    monkeypatch.delenv("DOKIMI_RESPONSE_CACHE", raising=False)
    _, seeds = _stub_run(monkeypatch, [_output(REP1), _output(REP2)])

    def refuse(path):
        raise OSError("read-only")

    monkeypatch.setattr(arms_cmd, "fresh_partial_destination", refuse)
    args = _args(tmp_path, "--reps", "2")
    with pytest.raises(InputError, match="cannot write"):
        args.func(args)
    assert seeds == []


def test_the_one_run_summary_names_the_errors(capsys):
    from dokimi.commands.arms import _print_summary

    _print_summary({"summary": {"per_arm": {"baseline": {"avg_aggregate": 50.0},
                                            "docs": {"avg_aggregate": 44.4, "delta_vs_baseline": -5.6, "errors": 2}}}},
                   "baseline")
    out = capsys.readouterr().out
    assert f"  {'docs':<24} 44.4 (delta -5.6) (2 errors)" in out
    assert f"  {'baseline':<24} 50.0\n" in out


def test_a_row_without_n_shows_zero():
    one = _one_run_with(True)
    del one["summary"]["per_arm"]["docs"]["significance"]["n"]
    one["summary"]["interactions"] = [{"interaction": 1.0, "p": 0.5, "significant_adjusted": None}]
    rows = [line for line in render_arms_report(one).splitlines() if line.endswith("| 0 |")]
    assert len(rows) == 2


# ---- review round ---------------------------------------------------------------------------------


def test_each_rep_judges_with_a_fresh_context_store_and_its_own_usage(monkeypatch, tmp_path):
    from dokimi.eval.judge_context import JudgeContextStore
    from dokimi.eval.grader import GraderUsage

    monkeypatch.delenv("DOKIMI_RESPONSE_CACHE", raising=False)
    judge = SimpleNamespace(usage=GraderUsage())
    stores, calls_at_start, redrawn_at_start = [], [], []

    def hook(prepared):
        stores.append(prepared.runner.judge_context)
        calls_at_start.append(judge.usage.metrics()["calls"])
        redrawn_at_start.append(judge.usage.metrics()["redrawn_judgements"])
        for _ in range(20):
            judge.usage.add(None)
        judge.usage.note_redraw()

    runner, _ = _stub_run(monkeypatch, [_output(REP1), _output(REP2), _output(REP3)], judge=judge, run_hook=hook)
    args = _args(tmp_path, "--reps", "3")
    args.func(args)
    assert calls_at_start == [0, 0, 0]  # the second and third rep do not start from the earlier reps' 20 calls
    assert redrawn_at_start == [0, 0, 0]  # the redraw count is reset too, not carried from earlier reps
    assert all(isinstance(st, JudgeContextStore) and st.mode == "arm" for st in stores)
    assert len({id(st) for st in stores}) == 3
    stores[0].put("q0", "docs", "skill A")
    stores[1].put("q0", "docs", "skill B")  # other skills for the same key: not ambiguous in a fresh store
    assert stores[1].digest_of("q0", "docs") is not None


def test_ask_rows_are_not_pooled_with_the_answer_rows():
    def with_ask(delta):
        out = _output([0] * 10)
        out["evaluations"] += [
            {"question_id": f"a{i}", "expected_outcome": "ask",
             "scores": {"baseline": {"aggregate": 40.0}, "docs": {"aggregate": 40.0 + delta}}} for i in range(10)]
        return out

    docs = pool_reps([with_ask(20), with_ask(20)], baseline_arm="baseline")["comparisons"]["docs"]
    assert docs["test"]["delta_mean"] == 0 and docs["test"]["n"] == 10
    assert len(docs["questions"]) == 10
    assert docs["verdict"] != DIFFERS


def test_the_floor_is_compared_unrounded():
    # delta 0.012 against a floor of 0.014, which rounds to 0.01: the rounded floor would call it a difference
    docs = pool_reps([_output([0.005] * 10), _output([0.019] * 10)], baseline_arm="baseline")["comparisons"]["docs"]
    assert docs["noise_floor"] == 0.01
    assert docs["test"]["significant_adjusted"] is True
    assert docs["verdict"] == WITHIN_NOISE
    assert "_exact" not in docs


def test_a_pooled_delta_against_the_sign_of_every_rep_is_within_noise():
    reps = []
    for i in range(10):  # every rep: a shared question at +11 and one question of its own at -10
        out = _output([0] * 10)
        out["evaluations"] = [
            {"question_id": "shared", "scores": {"baseline": {"aggregate": 50.0}, "docs": {"aggregate": 61.0}}},
            {"question_id": f"own{i}", "scores": {"baseline": {"aggregate": 50.0}, "docs": {"aggregate": 40.0}}}]
        reps.append(out)
    docs = pool_reps(reps, baseline_arm="baseline")["comparisons"]["docs"]
    assert docs["per_rep_delta"] == [0.5] * 10
    assert docs["test"]["delta_mean"] < 0 and docs["test"]["significant_adjusted"] is True
    assert docs["verdict"] == WITHIN_NOISE


def test_small_deltas_and_floors_keep_their_digits_in_the_report():
    pooled = pool_reps([_output([0.01] * 10), _output([0.04] * 10)], baseline_arm="baseline")
    text = render_arms_reps_report({**pooled, "library_name": "p"})
    row = next(line for line in text.splitlines() if line.startswith("| `docs` | +0.01"))
    assert "| +0.04 | 0.03 |" in row
    assert "+0.0 " not in row


def test_the_pooled_artifact_takes_the_run_envelope_commit():
    pooled = pool_reps([_output(REP1), _output(REP2)], baseline_arm="baseline")
    doc = {"schema_version": "arms_reps.v1", **pooled, "inputs": ["a.rep1.json"], "dokimi_commit": None}
    validate_artifact("arms_reps", json.loads(json.dumps(doc)))
    validate_artifact("arms_reps", {**json.loads(json.dumps(doc)), "dokimi_commit": "a" * 40})


def test_reps_without_a_judge_are_refused_before_any_rep(monkeypatch, tmp_path):
    from dokimi.utils import InputError

    monkeypatch.delenv("DOKIMI_RESPONSE_CACHE", raising=False)
    _, seeds = _stub_run(monkeypatch, [])
    args = _args(tmp_path, "--reps", "2")
    args.judge = False
    with pytest.raises(InputError, match="--judge"):
        args.func(args)
    assert seeds == []


def test_a_rep_that_left_the_comparison_unscored_cannot_differ():
    unscored = _output([10] * 10)
    for ev in unscored["evaluations"]:
        ev["scores"]["docs"] = {"aggregate": None, "error": "judge failed"}
    pooled = pool_reps([_output([10] * 10), _output([10] * 10), unscored], baseline_arm="baseline")
    docs = pooled["comparisons"]["docs"]
    assert docs["per_rep_delta"] == [10.0, 10.0, None]
    assert docs["verdict"] == INCONCLUSIVE


# 12 questions over 3 reps, passes of (baseline, docs): eight gain, three pass every time, one never does.
PASSES = [(0, 3), (0, 2), (0, 2), (0, 2), (1, 3), (1, 3), (2, 3), (1, 2), (3, 3), (3, 3), (3, 3), (0, 0)]


def _raw(scale=1.0, reps=3):
    """The raw scores of ``PASSES`` per question and rep, docs then baseline, a pass scored ``scale``."""
    return [[[scale * (r < p[arm]) for r in range(reps)] for p in PASSES] for arm in (1, 0)]


def test_reps_scored_0_or_1_take_the_clustered_score_interval_and_keep_their_verdict():
    """#2313: these pass rates over 3 reps kept the sign-flip inversion, [0.2, 0.6667]; p and the verdict do not move."""
    docs, base = _raw()
    outputs = [{"arms": ["baseline", "docs"], "answers": [], "evaluations": [
        {"question_id": f"q{i:02d}", "scores": {"docs": {"aggregate": d[r]}, "baseline": {"aggregate": b[r]}}}
        for i, (d, b) in enumerate(zip(docs, base, strict=True))]} for r in range(3)]
    pooled = pool_reps(outputs, baseline_arm="baseline")
    row = pooled["comparisons"]["docs"]
    test = row["test"]
    assert (test["ci_method"], test["ci_lo"], test["ci_hi"]) == ("tango_score_clustered", 0.0133, 0.714)
    assert (test["delta_mean"], test["p"], test["p_adjusted"], test["significant_adjusted"]) == (0.42, 0.0078, 0.0078, True)
    assert (row["noise_floor"], row["verdict"]) == (0.25, DIFFERS)
    assert "| [+0.013, +0.7] | 0.0078 |" in render_arms_reps_report({**pooled, "library_name": "p"})


def test_more_reps_of_a_question_do_not_narrow_the_interval():
    """#2313: the reps of a question can move together, so a question is one pair: 10 times the reps give the same ends,
    and a question with a single rep takes the score interval too."""
    docs, base = [[1.0, 1.0, 0.0]] * 8, [[1.0, 0.0, 0.0]] * 8
    three, thirty = reps_test(docs, base), reps_test([r * 10 for r in docs], [r * 10 for r in base])
    one = reps_test([*docs[:7], [1.0]], [*base[:7], [0.0]])
    assert [t["ci_method"] for t in (three, thirty, one)] == ["tango_score_clustered"] * 3
    assert (three["ci_lo"], three["ci_hi"]) == (thirty["ci_lo"], thirty["ci_hi"]) == (-0.1785, 0.7102)
    assert (one["ci_lo"], one["ci_hi"]) == (-0.1225, 0.7705)


@pytest.mark.parametrize(("docs", "base"), [
    (_raw(100.0)[0], _raw(100.0)[1]),
    ([[0.5, 0.5, 1.0], *_raw()[0][1:]], _raw()[1]),
    ([[0.4, 0.6, 1.0]] * 8, [[0.0, 0.5, 0.5]] * 8),
], ids=["0 and 100", "one graded score", "graded scores"])
def test_reps_with_another_score_keep_the_inversion(docs, base):
    """#2313: decided on the raw scores: a mean of 2/3 or 1/2 can come from graded scores, which are no pass rate."""
    assert reps_test(docs, base)["ci_method"] == "sign_flip_inversion"
