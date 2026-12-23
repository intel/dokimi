# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`skill sensitivity`: the one-sentence ablation proxy, its paired interval, and the command."""

from __future__ import annotations

import json
import random
import re
from pathlib import Path
from statistics import fmean, stdev

import pytest

from dokimi import llm
from dokimi.cli import build_parser
from dokimi.metrics.usage import UsageRecord
from dokimi.novelty import cost as novelty_cost
from dokimi.novelty.client import LLMClient
from dokimi.novelty.routing import Candidate
from dokimi.novelty.sensitivity import (
    _interval_method,
    ablations,
    arm_plan,
    paired_delta,
    run_sensitivity,
    split_sentences,
)
from dokimi.files import InputError

GOLD_DESCRIPTION = ("Triage a failing build log. Use when CI fails on a merge request. "
                    "Never for runtime profiling.")
KEY_SENTENCE = 1  # the only sentence that carries the selection signal in the fake selector
RIVALS = [Candidate(name="rival-a", description="Profile a slow binary with perf"),
          Candidate(name="rival-b", description="Tune a slow database query")]
GOLD = Candidate(name="gold-skill", description=GOLD_DESCRIPTION)
QUERIES = ["CI failed on my merge request, why?", "my merge request pipeline is red",
           "the merge request build broke after the rebase"]


def _signal_transport(prompt: str, system: str | None):
    """Picks the gold card when it still carries the key sentence, else the first rival."""
    cards = re.findall(r"^(\d+)\. (.+)$", prompt.split("TOOLS:", 1)[1], re.M)
    gold_pos = next(int(n) for n, card in cards if card.startswith("gold-skill "))
    gold_card = next(card for _n, card in cards if card.startswith("gold-skill "))
    if "merge request" in gold_card:
        return json.dumps({"pick": gold_pos}), None
    rival_pos = next(int(n) for n, card in cards if card.startswith("rival-a "))
    return json.dumps({"pick": rival_pos}), None


def _client(transport=_signal_transport):
    return LLMClient(model="selector-m", role="selector", transport=transport)


def _row(query, correct=None, error=None):
    row = {"query": query, "repeat": 0}
    if error:
        row["error"] = error
    elif correct is None:
        row.update(picked=None, abstained=True)
    else:
        row.update(picked="x", correct=correct)
    return row


# --- sentences and ablations -------------------------------------------------------------------

def test_sentences_split_at_terminal_punctuation_and_keep_each_whole():
    assert split_sentences(GOLD_DESCRIPTION) == [
        "Triage a failing build log.", "Use when CI fails on a merge request.",
        "Never for runtime profiling.",
    ]


def test_an_abbreviation_does_not_end_a_sentence():
    assert split_sentences("Use for PDFs, e.g. forms. Not for slides.") == [
        "Use for PDFs, e.g. forms.", "Not for slides."]


@pytest.mark.parametrize("ending", ["envs.", "devs.", "pcf."])
def test_a_word_ending_like_an_abbreviation_still_ends_a_sentence(ending):
    assert split_sentences(f"Manages Python {ending} Use when a venv breaks.") == [
        f"Manages Python {ending}", "Use when a venv breaks."]


@pytest.mark.parametrize("abbreviation", ['"e.g."', '“e.g.”', '“‘e.g.’”'])
def test_quoted_abbreviation_stays_in_the_sentence(abbreviation):
    first = f"Use {abbreviation} when introducing examples."
    second = "Never use for profiling."
    gold = Candidate("gold-skill", f"{first} {second}")
    assert split_sentences(gold.description) == [first, second]
    assert [field[0].description for _, field in arm_plan(gold, RIVALS)[1:]] == [second, first]


@pytest.mark.parametrize("sentence", ['"Fix failing builds."', '“Fix failing builds.”', '“Did it say ‘builds fail?’”'])
def test_sentence_boundaries_keep_closing_quotes(sentence):
    assert split_sentences(f"{sentence} Never use for profiling.") == [
        sentence, "Never use for profiling.",
    ]
    gold = Candidate("gold-skill", f"{sentence} Never use for profiling.")
    assert arm_plan(gold, RIVALS)[2][1][0].description == sentence


def test_whitespace_runs_collapse_and_an_empty_description_has_no_sentence():
    assert split_sentences("  One   line\n with  breaks. Two. ") == ["One line with breaks.", "Two."]
    assert split_sentences("   ") == []


def test_each_ablation_removes_exactly_one_sentence_and_keeps_the_order():
    cards = [(a.index, a.description) for a in ablations(GOLD_DESCRIPTION)]
    assert cards == [
        (0, "Use when CI fails on a merge request. Never for runtime profiling."),
        (1, "Triage a failing build log. Never for runtime profiling."),
        (2, "Triage a failing build log. Use when CI fails on a merge request."),
    ]


def test_a_one_sentence_description_ablates_to_the_bare_name():
    (only,) = ablations("Triage a failing build log.")
    assert only.description == ""
    assert Candidate(name="gold-skill", description=only.description).card == "gold-skill"


def test_the_arms_differ_only_in_the_gold_card():
    plan = arm_plan(GOLD, RIVALS)
    assert [label for label, _ in plan] == ["baseline", "sentence 0", "sentence 1", "sentence 2"]
    for _label, field in plan:
        assert field[1:] == RIVALS
    assert plan[0][1][0] == GOLD


def test_every_arm_uses_the_same_whitespace_for_remaining_text():
    gold = Candidate(name="gold-skill", description="First  sentence.\nSecond sentence.\nThird sentence.")
    plan = arm_plan(gold, RIVALS)
    assert plan[0][1][0].description == "First sentence. Second sentence. Third sentence."
    assert plan[3][1][0].description == "First sentence. Second sentence."
    result = run_sensitivity(gold, RIVALS, QUERIES[:1], client=_client())
    assert result["baseline_card"] == plan[0][1][0].card
    assert result["sentences"][2]["ablated_card"] == plan[3][1][0].card


# --- the paired interval -----------------------------------------------------------------------
# The zero-width tests of an all-equal sample are the open-end tests below since #2114: same delta and significant.

def test_identical_arms_have_no_delta_and_open_ends():
    # docs/skill-sensitivity.md: every query moving by the same amount (here 0) leaves both ends null (#2114)
    rows = [_row(q, correct=True) for q in ["a", "b", "c", "d"]] + [
        _row("e", correct=False), _row("e", correct=True)]
    result = paired_delta(rows, rows)
    assert result["delta"] == 0.0
    assert (result["ci_low"], result["ci_high"]) == (None, None)
    assert result["significant"] is False
    assert (result["queries_worse"], result["queries_better"]) == (0, 0)


def test_an_arm_that_loses_every_query_is_a_significant_negative_delta():
    base = [_row(f"q{i}", correct=True) for i in range(12)]
    arm = [_row(f"q{i}", correct=False) for i in range(12)]
    result = paired_delta(base, arm)
    assert result["delta"] == -1.0
    assert (result["baseline_rate"], result["ablated_rate"]) == (1.0, 0.0)
    assert result["significant"] is True
    assert result["queries_worse"] == 12


def test_a_single_query_moving_is_not_called_significant_with_few_queries():
    base = [_row("q1", correct=True), _row("q2", correct=True), _row("q3", correct=True)]
    arm = [_row("q1", correct=False), _row("q2", correct=True), _row("q3", correct=True)]
    result = paired_delta(base, arm)
    assert result["delta"] == pytest.approx(-1 / 3, abs=1e-4)
    assert result["significant"] is False
    assert result["queries_worse"] == 1


def test_a_failed_call_is_no_attempt_and_its_query_is_dropped_when_nothing_is_left():
    base = [_row("q1", correct=True), _row("q2", error="timeout")]
    arm = [_row("q1", correct=True), _row("q2", correct=False)]
    result = paired_delta(base, arm)
    assert (result["n_queries"], result["n_queries_dropped"]) == (1, 1)
    assert result["delta"] == 0.0


def test_queries_with_only_errors_in_both_arms_are_counted_as_dropped():
    rows = [_row("q1", correct=True), _row("q2", error="timeout")]
    result = paired_delta(rows, rows)
    assert (result["n_queries"], result["n_queries_dropped"]) == (1, 1)
    assert result["delta"] == 0.0


def test_failed_repeats_do_not_weight_queries_differently_across_arms():
    base = [_row("q1", correct=True), _row("q1", correct=True),
            _row("q2", correct=False), _row("q2", error="timeout")]
    arm = [_row("q1", correct=True), _row("q1", error="timeout"),
           _row("q2", correct=False), _row("q2", correct=False)]
    result = paired_delta(base, arm)
    assert (result["delta"], result["ci_low"], result["ci_high"]) == (0.0, None, None)
    assert result["baseline_rate"] == result["ablated_rate"] == 0.5
    assert (result["queries_worse"], result["queries_better"]) == (0, 0)


def test_an_abstention_counts_as_a_miss_in_the_denominator():
    base = [_row("q1", correct=True)]
    arm = [_row("q1", correct=None)]
    assert paired_delta(base, arm)["delta"] == -1.0


def test_no_shared_query_gives_no_delta_rather_than_a_zero():
    result = paired_delta([_row("a", correct=True)], [_row("b", correct=True)])
    assert result == {"n_queries": 0, "n_queries_dropped": 2, "baseline_rate": None, "ablated_rate": None,
                      "delta": None, "ci_low": None, "ci_high": None, "significant": False,
                      "queries_worse": 0, "queries_better": 0}


def test_one_shared_query_is_never_called_significant():
    base = [_row("q1", correct=True)]
    arm = [_row("q1", correct=False)]
    result = paired_delta(base, arm)
    assert (result["delta"], result["ci_low"], result["ci_high"]) == (-1.0, None, None)
    assert result["significant"] is False


def test_the_interval_is_reproducible_under_one_seed():
    base = [_row(f"q{i}", correct=i % 3 != 0) for i in range(9)]
    arm = [_row(f"q{i}", correct=i % 2 == 0) for i in range(9)]
    assert paired_delta(base, arm, seed=5) == paired_delta(base, arm, seed=5)


def _seeded_rows(seed, queries=8, repeats=3):
    rng = random.Random(seed)
    base = [{"query": f"q{i}", "correct": rng.random() < 0.7} for i in range(queries) for _ in range(repeats)]
    arm = [{"query": f"q{i}", "correct": rng.random() < 0.5} for i in range(queries) for _ in range(repeats)]
    return base, arm


def _per_query_deltas(base, arm):
    rates = {}
    for name, rows in (("base", base), ("arm", arm)):
        tally = {}
        for row in rows:
            tally.setdefault(row["query"], []).append(row["correct"])
        rates[name] = {q: sum(v) / len(v) for q, v in tally.items()}
    return [rates["arm"][q] - rates["base"][q] for q in sorted(rates["base"])]


def test_the_interval_is_the_student_t_interval_of_the_query_deltas():
    # docs/skill-sensitivity.md: a 95% Student-t interval of the per-query deltas (#2042)
    scipy_stats = pytest.importorskip("scipy.stats")
    base, arm = _seeded_rows(69)
    deltas = _per_query_deltas(base, arm)
    half = scipy_stats.t.ppf(0.975, len(deltas) - 1) * stdev(deltas) / len(deltas) ** 0.5
    result = paired_delta(base, arm)
    assert (result["ci_low"], result["ci_high"]) == (round(fmean(deltas) - half, 4), round(fmean(deltas) + half, 4))


def test_the_interval_is_clipped_to_the_range_a_rate_change_can_take():
    pytest.importorskip("scipy.stats")
    base = [_row(f"q{i}", correct=True) for i in range(5)]
    arm = [_row(f"q{i}", correct=i == 4) for i in range(5)]  # deltas -1, -1, -1, -1, 0: the t interval opens at -1.355
    result = paired_delta(base, arm)
    assert result["ci_low"] == -1.0
    assert result["ci_high"] == -0.2447


def test_without_scipy_the_interval_is_the_seeded_bootstrap(monkeypatch):
    from dokimi.eval import stats
    from dokimi.novelty.sensitivity import RESAMPLES

    monkeypatch.setattr(stats, "HAS_SCIPY", False)
    base, arm = _seeded_rows(69)
    expected = stats.bootstrap_ci(_per_query_deltas(base, arm), seed=5, n_resamples=RESAMPLES)
    result = paired_delta(base, arm, seed=5)
    assert (result["ci_low"], result["ci_high"]) == (expected["lo"], expected["hi"])


def test_four_queries_that_all_get_worse_are_below_the_floor():
    base = [_row(f"q{i}", correct=True) for i in range(4)]
    arm = [_row(f"q{i}", correct=False) for i in range(4)]
    result = paired_delta(base, arm)
    assert (result["ci_low"], result["ci_high"], result["significant"]) == (None, None, False)


@pytest.mark.parametrize("arm_correct,expected", [
    (False, (-1.0, None, None, True)),  # every query from always to never picked: a sign test gives p = 2/256
    (True, (0.0, None, None, False)),
])
def test_eight_queries_that_all_move_alike_give_open_ends_beside_the_delta(arm_correct, expected):
    # docs/skill-sensitivity.md: every query moving by the same amount leaves ci_low and ci_high null (#2114)
    base = [_row(f"q{i}", correct=True) for i in range(8)]
    arm = [_row(f"q{i}", correct=arm_correct) for i in range(8)]
    result = paired_delta(base, arm)
    assert (result["delta"], result["ci_low"], result["ci_high"], result["significant"]) == expected


@pytest.mark.parametrize("queries,significant", [(5, False), (6, True)])
def test_open_ends_are_significant_only_where_a_sign_test_rejects(queries, significant):
    # docs/skill-sensitivity.md: five queries that all move alike give an exact sign-test p of 0.0625 (#2115 review)
    base = [_row(f"q{i}", correct=True) for i in range(queries)]
    arm = [_row(f"q{i}", correct=False) for i in range(queries)]
    result = paired_delta(base, arm)
    assert (result["ci_low"], result["ci_high"], result["significant"]) == (None, None, significant)


def _rate_rows(hits, attempts):
    """One query per entry: ``hits[i]`` correct replies out of ``attempts[i]``."""
    return [_row(f"q{i}", correct=j < h) for i, (h, n) in enumerate(zip(hits, attempts, strict=True)) for j in range(n)]


def test_deltas_that_differ_by_less_than_the_rounding_are_not_constant_deltas():
    # deltas 100/201 four times and 99/199 once: both rounded ends are 0.4975, the t interval is [0.49749, 0.49752] above 0
    pytest.importorskip("scipy.stats")
    base = _rate_rows([0] * 5, [1] * 5)
    arm = _rate_rows([100] * 4 + [99], [201] * 4 + [199])
    result = paired_delta(base, arm)
    assert result["ci_low"] == result["ci_high"] == 0.4975
    assert (result["n_queries"], result["significant"]) == (5, True)


def test_five_equal_deltas_stay_below_the_zero_width_floor():
    base = _rate_rows([0] * 5, [1] * 5)
    arm = _rate_rows([100] * 5, [201] * 5)
    assert paired_delta(base, arm)["significant"] is False


def _rows_of(hits):
    """One query per entry of ``hits``, one row per bool of it."""
    return [_row(f"q{i}", correct=c) for i, query_hits in enumerate(hits) for c in query_hits]


@pytest.mark.parametrize("base_hits,arm_hits,significant", [
    # deltas +1, +1, +1, +1, +0.5: five queries, an interval above 0 of non-zero width, so the floor is 5
    ([[False]] * 5, [[True]] * 4 + [[True, False]], True),
    # deltas -1, -1, -1, -1, -0.5: the same below 0
    ([[True]] * 5, [[False]] * 4 + [[True, False]], True),
    # deltas +0.5, -0.5, 0, +0.25, -0.25: the interval spans 0 inside (-1, 1)
    ([[True, False]] * 5, [[True], [False], [True, False], [True, True, True, False], [True, False, False, False]], False),
])
def test_a_t_interval_is_significant_when_it_excludes_zero_on_either_side(base_hits, arm_hits, significant):
    pytest.importorskip("scipy.stats")
    result = paired_delta(_rows_of(base_hits), _rows_of(arm_hits))
    assert result["ci_low"] != result["ci_high"] and result["significant"] is significant


def test_an_interval_that_rounds_to_zero_but_excludes_it_is_significant():
    # docs/skill-sensitivity.md: `significant` reads the ends before rounding; the t interval of these six deltas opens at 1.46e-6
    pytest.importorskip("scipy.stats")
    base = _rate_rows([9, 0, 0, 0, 0, 0], [20] * 6)
    arm = _rate_rows([0, 10, 14, 14, 15, 16], [20] * 6)  # deltas -0.45, 0.5, 0.7, 0.7, 0.75, 0.8
    result = paired_delta(base, arm)
    assert (result["ci_low"], result["significant"]) == (0.0, True)


def test_an_interval_that_rounds_to_zero_and_includes_it_is_not_significant():
    pytest.importorskip("scipy.stats")
    base = _rate_rows([9, 0, 0, 0, 0, 0], [20] * 6)
    arm = _rate_rows([0, 10, 14, 14, 15, 15], [20] * 6)  # the last delta is 0.05 lower: the interval opens below 0
    result = paired_delta(base, arm)
    assert (result["ci_low"] < 0.0, result["significant"]) == (True, False)


@pytest.mark.parametrize("queries,significant", [(5, False), (6, True)])
def test_without_scipy_equal_deltas_keep_the_zero_width_floor(monkeypatch, queries, significant):
    from dokimi.eval import stats

    monkeypatch.setattr(stats, "HAS_SCIPY", False)
    base = [_row(f"q{i}", correct=True) for i in range(queries)]
    arm = [_row(f"q{i}", correct=False) for i in range(queries)]
    assert paired_delta(base, arm)["significant"] is significant


@pytest.mark.parametrize("used,has_scipy,names_bootstrap", [
    (set(), True, False),
    (set(), False, True),
    ({None}, False, True),
    ({"degenerate"}, False, True),
    ({"degenerate"}, True, False),
    ({"student_t"}, False, False),
    ({"percentile_bootstrap"}, True, True),
])
def test_the_interval_named_follows_the_methods_used_before_scipy_is_asked(monkeypatch, used, has_scipy, names_bootstrap):
    from dokimi.eval import stats

    monkeypatch.setattr(stats, "HAS_SCIPY", has_scipy)
    assert _interval_method(used).startswith("percentile bootstrap") is names_bootstrap


def test_a_scipy_that_does_not_load_labels_the_bootstrap_interval_it_gave(monkeypatch):
    from dokimi.eval import stats

    def broken():
        raise ImportError("native dependency")

    monkeypatch.setattr(stats, "HAS_SCIPY", True)
    monkeypatch.setattr(stats, "_sp_stats", broken)

    def transport(prompt, system):  # the rebase query always goes to the rival, so the deltas differ
        return _signal_transport(prompt.replace("merge request", "mr") if "rebase" in prompt else prompt, system)

    result = run_sensitivity(GOLD, RIVALS, QUERIES, client=_client(transport), seed=0, repeats=1)
    assert result["ci"]["method"] == "percentile bootstrap over queries, 2000 resamples, clipped to [-1, 1]"


@pytest.mark.parametrize("has_scipy,method", [
    (True, "Student-t interval of the per-query deltas, clipped to [-1, 1]"),
    (False, "percentile bootstrap over queries, 2000 resamples, clipped to [-1, 1]"),
])
def test_the_result_names_the_interval_the_run_used(monkeypatch, has_scipy, method):
    # docs/skill-sensitivity.md: `ci.method` names the interval the run used (#2115 review)
    from dokimi.eval import stats

    monkeypatch.setattr(stats, "HAS_SCIPY", has_scipy)
    result = run_sensitivity(GOLD, RIVALS, QUERIES, client=_client(), seed=0, repeats=1)
    assert result["ci"]["method"] == method


def _no_effect_rows(seed, queries, repeats):
    """Each query's rate uniform on 0.3-0.7, the ablated arm's that plus uniform(-0.1, 0.1): no effect on average."""
    rng = random.Random(seed)
    base, arm = [], []
    for i in range(queries):
        rate = rng.uniform(0.3, 0.7)
        ablated = rate + rng.uniform(-0.1, 0.1)
        for _ in range(repeats):
            base.append({"query": f"q{i}", "correct": rng.random() < rate})
            arm.append({"query": f"q{i}", "correct": rng.random() < ablated})
    return base, arm


def test_a_sentence_with_no_effect_is_held_at_95_percent_and_significant_at_5():
    # The percentile bootstrap held 0 in 87.9% of these datasets and called 12.3% significant (#2042)
    pytest.importorskip("scipy.stats")
    seeds = range(1000, 3000)
    results = [paired_delta(*_no_effect_rows(seed, queries=5, repeats=3), seed=seed) for seed in seeds]
    two_se = 2 * (0.95 * 0.05 / len(seeds)) ** 0.5
    held = [(r["ci_low"] is None or r["ci_low"] <= 0) and (r["ci_high"] is None or 0 <= r["ci_high"]) for r in results]
    assert sum(held) / len(seeds) >= 0.95 - two_se
    assert sum(r["significant"] for r in results) / len(seeds) <= 0.05 + two_se


# --- the run, with a mocked selector -----------------------------------------------------------

def test_the_key_sentence_is_the_largest_effect_and_the_others_are_not():
    six = QUERIES + ["profiling a slow binary", "tune a slow query", "why is my pipeline stuck"]  # all six move alike: significance needs six
    result = run_sensitivity(GOLD, RIVALS, six, client=_client(), seed=0, repeats=1)
    assert result["baseline"]["selection_rate"] == 1.0
    by_index = {s["index"]: s for s in result["sentences"]}
    assert by_index[KEY_SENTENCE]["delta"] == -1.0
    assert by_index[KEY_SENTENCE]["significant"] is True
    assert by_index[0]["delta"] == 0.0 and by_index[2]["delta"] == 0.0
    assert result["largest"][0] == KEY_SENTENCE
    assert by_index[KEY_SENTENCE]["sentence"] == "Use when CI fails on a merge request."
    assert "merge request" not in by_index[KEY_SENTENCE]["ablated_card"]


def test_the_selector_sees_the_same_competitors_in_every_arm():
    seen: list[str] = []

    def recording(prompt, system):
        seen.append(prompt)
        return _signal_transport(prompt, system)

    run_sensitivity(GOLD, RIVALS, QUERIES[:1], client=_client(recording), seed=0, repeats=1)
    assert len(seen) == 4  # baseline and three ablations, one query each
    for prompt in seen:
        assert "rival-a Profile a slow binary with perf" in prompt
        assert "rival-b Tune a slow database query" in prompt


def test_a_spend_cap_stop_keeps_the_finished_arms_and_says_so(monkeypatch):
    import dokimi.novelty.sensitivity as sensitivity

    real = sensitivity.model_routing
    calls = {"n": 0}

    def capped_after_baseline(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:  # the first ablation is refused
            return {"n_calls": 0, "selection_rate": None, "selection_rate_among_answered": None,
                    "n_abstained": 0, "n_failed": 0, "noise": {}, "per_query": [],
                    "cap_stop": "spend cap reached", "stop_reason": "spend_cap"}
        return real(*args, **kwargs)

    monkeypatch.setattr(sensitivity, "model_routing", capped_after_baseline)
    result = run_sensitivity(GOLD, RIVALS, QUERIES, client=_client(), seed=0, repeats=1)
    assert result["sentences"] == []
    assert result["partial"]["reason"] == "spend_cap"
    assert result["partial"]["calls_done"] == len(QUERIES)
    assert result["partial"]["calls_planned"] == 4 * len(QUERIES)
    assert result["largest"] == []


def test_a_cap_on_the_baseline_stops_before_any_ablation(monkeypatch):
    import dokimi.novelty.sensitivity as sensitivity

    def capped_at_once(*args, **kwargs):
        return {"n_calls": 0, "selection_rate": None, "selection_rate_among_answered": None,
                "n_abstained": 0, "n_failed": 0, "noise": {}, "per_query": [],
                "cap_stop": "spend cap reached", "stop_reason": "spend_cap"}

    monkeypatch.setattr(sensitivity, "model_routing", capped_at_once)
    result = run_sensitivity(GOLD, RIVALS, QUERIES, client=_client(), seed=0, repeats=1)
    assert result["sentences"] == [] and result["largest"] == []
    assert result["partial"]["reason"] == "spend_cap"


def test_a_capped_run_ranks_the_arms_that_finished(monkeypatch):
    import dokimi.novelty.sensitivity as sensitivity

    real = sensitivity.model_routing
    calls = {"n": 0}

    def capped_after_first_ablation(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 4:  # baseline and sentences 0 and 1 finish; sentence 2 is refused
            return {"n_calls": 0, "selection_rate": None, "selection_rate_among_answered": None,
                    "n_abstained": 0, "n_failed": 0, "noise": {}, "per_query": [],
                    "cap_stop": "spend cap reached", "stop_reason": "spend_cap"}
        return real(*args, **kwargs)

    monkeypatch.setattr(sensitivity, "model_routing", capped_after_first_ablation)
    result = run_sensitivity(GOLD, RIVALS, QUERIES, client=_client(), seed=0, repeats=1)
    assert [s["index"] for s in result["sentences"]] == [0, 1]
    assert result["largest"] == [1]  # the key sentence; sentence 0 has no effect
    assert result["partial"]["reason"] == "spend_cap"


# --- the command -------------------------------------------------------------------------------

def _parse(*argv):
    return build_parser().parse_args(list(argv))


def _skill(tmp_path, name, description):
    root = tmp_path / name
    root.mkdir()
    (root / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\n# Body\n\n## A section\n",
        encoding="utf-8")
    return f"skill:{root}"


def _field(tmp_path):
    artifact = _skill(tmp_path, "gold-skill", GOLD_DESCRIPTION)
    competitors = [_skill(tmp_path, r.name, r.description) for r in RIVALS]
    queries = tmp_path / "queries.json"
    queries.write_text(json.dumps(QUERIES), encoding="utf-8")
    return artifact, competitors, queries


def test_the_command_writes_the_sensitivity_record(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(novelty_cost, "client", lambda model, provider, role, args: _client())
    artifact, competitors, queries = _field(tmp_path)
    out = tmp_path / "sensitivity.json"
    args = _parse("skill", "sensitivity", artifact, "--competitors", *competitors,
                  "--queries", str(queries), "--model", "selector-m", "--out", str(out))
    args.func(args)
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["status"] == "ok"
    assert saved["sensitivity"]["largest"][0] == KEY_SENTENCE
    assert saved["sensitivity"]["sentences"][KEY_SENTENCE]["delta"] == -1.0
    assert saved["field"]["competitors"] == ["rival-a", "rival-b"]
    assert "sentence" in capsys.readouterr().out


def test_the_summary_prints_open_ends_and_says_what_the_star_means(tmp_path, monkeypatch, capsys):
    # docs/skill-sensitivity.md: every query moving alike saves null ends and prints [open] (#2114)
    monkeypatch.setattr(novelty_cost, "client", lambda model, provider, role, args: _client())
    artifact, competitors, queries = _field(tmp_path)
    six = tmp_path / "six.json"
    six.write_text(json.dumps(QUERIES + ["the merge request check failed", "merge request CI is red", "a red merge request"]),
                   encoding="utf-8")
    out = tmp_path / "sensitivity.json"
    args = _parse("skill", "sensitivity", artifact, "--competitors", *competitors,
                  "--queries", str(six), "--model", "selector-m", "--out", str(out))
    args.func(args)
    key = json.loads(out.read_text(encoding="utf-8"))["sensitivity"]["sentences"][KEY_SENTENCE]
    assert (key["delta"], key["ci_low"], key["ci_high"], key["significant"]) == (-1.0, None, None, True)
    printed = capsys.readouterr().out
    assert re.search(rf"(?m)^ +{KEY_SENTENCE} +-1\.000 \[open\]  \* +Use when CI fails", printed)
    assert re.search(r"(?m)^ +0 +\+0\.000 \[open\] +Triage", printed)
    assert ("* = significant: the interval excludes 0 on 5+ queries, or, with [open] ends, "
            "all 6+ queries moved the same way") in printed


@pytest.mark.parametrize("failed_repeats", [1, 2])
def test_the_command_reports_ablation_transport_failures(tmp_path, monkeypatch, capsys, failed_repeats):
    artifact = _skill(tmp_path, "gold-skill", "Fix failing builds.")
    rival = _skill(tmp_path, "rival-a", "Profile a slow binary.")
    queries = tmp_path / "queries.json"
    queries.write_text(json.dumps(QUERIES[:1]), encoding="utf-8")
    out = tmp_path / "sensitivity.json"
    replies = iter([False, False, *([True] * failed_repeats), *([False] * (2 - failed_repeats))])

    def provider(prompt, model, **kwargs):
        if next(replies):
            raise TimeoutError("selector timed out")
        position = re.search(r"(?m)^(\d+)\. gold-skill\b", prompt).group(1)
        return json.dumps({"pick": int(position)}), UsageRecord(cost_usd=0.01)

    monkeypatch.setattr(llm, "llm_call_with_usage", provider)
    args = _parse("skill", "sensitivity", artifact, "--competitors", rival, "--queries", str(queries),
                  "--model", "selector-m", "--out", str(out), "--reps", "2")
    if failed_repeats == 2:
        with pytest.raises(SystemExit, match="no shared queries"):
            args.func(args)
    else:
        # docs/quickstart.md exit codes, row 1: a model call that failed and the run went on exits 1 once the result is saved (#2064)
        with pytest.raises(SystemExit, match="1 of 4 model call.s. failed") as stop:
            args.func(args)
        assert stop.value.code == 1

    saved = json.loads(out.read_text(encoding="utf-8"))
    (sentence,) = saved["sensitivity"]["sentences"]
    assert sentence["n_failed"] == failed_repeats
    assert [row["repeat"] for row in sentence["errors"]] == list(range(failed_repeats))
    assert all(row["query"] == QUERIES[0] and "selector timed out" in row["error"]
               for row in sentence["errors"])
    printed = capsys.readouterr()
    assert "selector timed out" in printed.err
    if failed_repeats == 2:
        assert saved["status"] == "failed"
        assert "OK Saved" not in printed.out
        assert sentence["delta"] is None
    else:
        assert saved["status"] == "partial"  # the delta leaves the failed repeat out
        assert sentence["delta"] == 0.0


def test_the_json_document_of_a_run_with_a_failed_call_is_partial_and_the_exit_is_1(tmp_path, monkeypatch, capsys):
    artifact = _skill(tmp_path, "gold-skill", "Fix failing builds.")
    rival = _skill(tmp_path, "rival-a", "Profile a slow binary.")
    queries = tmp_path / "queries.json"
    queries.write_text(json.dumps(QUERIES[:1]), encoding="utf-8")
    replies = iter([False, False, True, False])

    def provider(prompt, model, **kwargs):
        if next(replies):
            raise TimeoutError("selector timed out")
        position = re.search(r"(?m)^(\d+)\. gold-skill\b", prompt).group(1)
        return json.dumps({"pick": int(position)}), UsageRecord(cost_usd=0.01)

    monkeypatch.setattr(llm, "llm_call_with_usage", provider)
    args = _parse("skill", "sensitivity", artifact, "--competitors", rival, "--queries", str(queries),
                  "--model", "selector-m", "--out", str(tmp_path / "sensitivity.json"), "--reps", "2", "--json")
    with pytest.raises(SystemExit) as stop:
        args.func(args)
    assert stop.value.code == 1
    document = json.loads(capsys.readouterr().out)
    assert document["status"] == "partial"
    assert document["data"]["sensitivity"]["sentences"][0]["n_failed"] == 1
    saved = json.loads((tmp_path / "sensitivity.json").read_text(encoding="utf-8"))
    assert saved["status"] == "partial"  # the file says so too: the rates leave the failed call out


def test_a_failed_call_before_a_budget_stop_exits_1_not_3(tmp_path, monkeypatch):
    artifact = _skill(tmp_path, "gold-skill", "Fix failing builds. Read the CI log.")
    rival = _skill(tmp_path, "rival-a", "Profile a slow binary.")
    queries = tmp_path / "queries.json"
    queries.write_text(json.dumps(QUERIES[:1]), encoding="utf-8")
    out = tmp_path / "sensitivity.json"
    calls = []

    def provider(prompt, model, **kwargs):
        calls.append(prompt)
        if len(calls) == 1:
            raise TimeoutError("selector timed out")
        position = re.search(r"(?m)^(\d+)\. gold-skill\b", prompt).group(1)
        if len(calls) == 2:
            return json.dumps({"pick": int(position)}), UsageRecord(cost_usd=0.01)
        return '{"pick": 0}', None

    monkeypatch.setattr(llm, "llm_call_with_usage", provider)
    args = _parse("skill", "sensitivity", artifact, "--competitors", rival, "--queries", str(queries),
                  "--model", "selector-m", "--out", str(out), "--reps", "2", "--max-usd", "1")
    # docs/quickstart.md exit codes: a failed model call exits 1 even when the cap stopped the run too
    with pytest.raises(SystemExit, match="1 of .* model call.s. failed, so this exits 1") as stop:
        args.func(args)
    assert stop.value.code == 1

    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["partial"]["reason"] == "no_price"
    assert saved["sensitivity"]["baseline"]["n_failed"] == 1


def test_a_baseline_with_no_reply_runs_no_ablation(tmp_path, monkeypatch, capsys):
    artifact, competitors, queries = _field(tmp_path)
    out = tmp_path / "sensitivity.json"
    calls = []

    def provider(prompt, model, **kwargs):
        calls.append(prompt)
        raise RuntimeError("503 Service Unavailable")

    monkeypatch.setattr(llm, "llm_call_with_usage", provider)
    args = _parse("skill", "sensitivity", artifact, "--competitors", *competitors,
                  "--queries", str(queries), "--model", "selector-m", "--out", str(out),
                  "--reps", "2", "--max-usd", "1")
    with pytest.raises(SystemExit, match="no shared queries"):
        args.func(args)

    saved = json.loads(out.read_text(encoding="utf-8"))
    assert len(calls) == len(QUERIES) * 2  # the baseline only
    assert saved["status"] == "failed"
    assert "partial" not in saved and "partial" not in saved["sensitivity"]
    assert saved["sensitivity"]["baseline"]["selection_rate"] is None
    assert saved["sensitivity"]["baseline"]["n_failed"] == len(QUERIES) * 2
    assert saved["sensitivity"]["sentences"] == []
    assert "503" in capsys.readouterr().err


@pytest.mark.parametrize("n_sentences", [1, 2])
def test_a_final_unpriced_reply_is_kept_in_its_completed_ablation(tmp_path, monkeypatch, n_sentences):
    description = "Fix failed builds." + (" Read the CI log." if n_sentences == 2 else "")
    artifact = _skill(tmp_path, "gold-skill", description)
    rival = _skill(tmp_path, "rival-a", "Profile a slow binary.")
    queries = tmp_path / "queries.json"
    queries.write_text(json.dumps(QUERIES[:1]), encoding="utf-8")
    out = tmp_path / "sensitivity.json"
    calls = []

    def provider(prompt, model, **kwargs):
        calls.append(prompt)
        position = re.search(r"(?m)^(\d+)\. gold-skill\b", prompt).group(1)
        if len(calls) == 1:
            return json.dumps({"pick": int(position)}), UsageRecord(cost_usd=0.01)
        return '{"pick": 0}', None

    monkeypatch.setattr(llm, "llm_call_with_usage", provider)
    args = _parse("skill", "sensitivity", artifact, "--competitors", rival,
                  "--queries", str(queries), "--model", "selector-m", "--out", str(out),
                  "--max-usd", "1")
    if n_sentences == 1:
        args.func(args)
    else:
        with pytest.raises(SystemExit, match="partial result, 2 of 3 model calls"):
            args.func(args)

    saved = json.loads(out.read_text(encoding="utf-8"))
    result = saved["sensitivity"]
    assert len(calls) == 2
    assert [row["index"] for row in result["sentences"]] == [0]
    assert result["sentences"][0]["delta"] == -1.0
    assert result["largest"] == [0]
    if n_sentences == 1:
        assert "partial" not in saved and "partial" not in result
    else:
        assert saved["partial"]["reason"] == "no_price"
        assert saved["partial"]["calls_done"] == 2
        assert saved["partial"]["calls_planned"] == 3


def test_the_dry_run_counts_one_arm_per_sentence_and_sends_nothing(tmp_path, monkeypatch, capsys):
    import dokimi.llm_pricing as pricing

    monkeypatch.setattr(LLMClient, "text",
                        lambda self, *a, **k: pytest.fail("the estimate made a model call"))
    monkeypatch.setattr(pricing, "list_cost_usd",
                        lambda model, provider, prompt, completion: prompt * 1e-6 + completion * 2e-6)
    artifact, competitors, queries = _field(tmp_path)
    args = _parse("skill", "sensitivity", artifact, "--competitors", *competitors,
                  "--queries", str(queries), "--model", "selector-m", "--reps", "2", "--dry-run")
    args.func(args)
    estimate = json.loads(capsys.readouterr().out)
    assert estimate["estimate_only"] is True
    assert estimate["arms"] == 4  # baseline + 3 sentences
    assert estimate["n_calls"] == 4 * len(QUERIES) * 2
    assert estimate["expected_usd"] > 0


def test_a_model_is_required(tmp_path):
    artifact, competitors, queries = _field(tmp_path)
    with pytest.raises(SystemExit):
        _parse("skill", "sensitivity", artifact, "--competitors", *competitors, "--queries", str(queries))


def test_headings_are_not_a_query_source(tmp_path):
    artifact, competitors, _queries = _field(tmp_path)
    with pytest.raises(SystemExit):
        _parse("skill", "sensitivity", artifact, "--competitors", *competitors,
               "--queries-from-headings", "--model", "m")


def test_a_field_with_no_competitor_is_refused_before_any_call(tmp_path, monkeypatch):
    monkeypatch.setattr(novelty_cost, "client",
                        lambda *a, **k: pytest.fail("a model call was made on an empty field"))
    artifact, _competitors, queries = _field(tmp_path)
    args = _parse("skill", "sensitivity", artifact, "--queries", str(queries), "--model", "m")
    with pytest.raises(Exception, match="no competitor|competitors|No competitors"):
        args.func(args)


def test_queries_with_no_content_word_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(novelty_cost, "client",
                        lambda *a, **k: pytest.fail("a model call was made with no usable query"))
    artifact, competitors, _queries = _field(tmp_path)
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(["the and of", "a an the"]), encoding="utf-8")
    args = _parse("skill", "sensitivity", artifact, "--competitors", *competitors,
                  "--queries", str(bad), "--model", "m")
    with pytest.raises(InputError, match="no usable queries"):
        args.func(args)


def test_an_empty_queries_file_is_refused_as_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(novelty_cost, "client",
                        lambda *a, **k: pytest.fail("a model call was made with no query"))
    artifact, competitors, _queries = _field(tmp_path)
    empty = tmp_path / "empty.json"
    empty.write_text("[]", encoding="utf-8")
    args = _parse("skill", "sensitivity", artifact, "--competitors", *competitors,
                  "--queries", str(empty), "--model", "m")
    with pytest.raises(InputError, match=r"--queries .*empty\.json holds no non-blank query"):
        args.func(args)


def test_a_device_as_queries_is_refused_before_it_is_read(tmp_path, monkeypatch):
    """``/dev/zero`` as ``--queries`` is an input error, not an unbounded read."""
    real = Path.read_text

    def read_text(self, *a, **k):
        if str(self) == "/dev/zero":
            pytest.fail("read /dev/zero, a device")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", read_text)
    artifact, competitors, _queries = _field(tmp_path)
    args = _parse("skill", "sensitivity", artifact, "--competitors", *competitors,
                  "--queries", "/dev/zero", "--model", "m", "--dry-run")
    with pytest.raises(InputError, match=r"^cannot read --queries /dev/zero: not a file$"):
        args.func(args)
