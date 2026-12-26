# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Placebo gating, the noise floor, atom-clustered CIs and context framing."""

import importlib
import json
import math
import random

from dokimi.novelty import cost as novelty_cost
import pytest

from dokimi.novelty.atoms import Atom
from dokimi.novelty.client import LLMClient
from dokimi.novelty.controls import PLACEBO_ARM, clustered_ci, placebo_gated
from dokimi.novelty.measure import ERRORED, ProbeRun, paired_outcomes, run_measurement
from dokimi.novelty.probes import Probe
from dokimi.novelty.report import build_probe_record
from dokimi.files import InputError

RIGHT, WRONG = "correct_complete", "wrong_other"


def _run(atom_id: str, arm: str, verdict: str, question: str = "q") -> ProbeRun:
    return ProbeRun(atom_id=atom_id, probe_kind="direct", arm=arm, question=question,
                    response="r", verdict=verdict)


def test_added_over_placebo_drops_gains_the_placebo_also_gets():
    runs = [
        _run("a", "no_artifact", WRONG), _run("a", "full", RIGHT), _run("a", "placebo", WRONG),
        _run("b", "no_artifact", WRONG), _run("b", "full", RIGHT), _run("b", "placebo", RIGHT),
    ]
    paired = paired_outcomes(runs)
    assert paired["added"] == 1.0
    assert paired["added_over_placebo"]["count"] == 1
    assert paired["added_over_placebo"]["rate"] == 0.5
    assert paired["added_over_placebo"]["n_paired"] == 2


def test_without_control_arms_the_output_has_no_control_keys():
    paired = paired_outcomes([_run("a", "no_artifact", WRONG), _run("a", "full", RIGHT)])
    assert "added_over_placebo" not in paired
    assert "noise_floor" not in paired
    assert paired["ci_cluster"] == "atom"


def test_noise_floor_nets_added_and_flags_degraded_inside_it():
    # With no artifact, a0-a1 flip wrong->right and a9 right->wrong between the two draws.
    base = [WRONG] * 8 + [RIGHT, RIGHT]
    repeat = [RIGHT, RIGHT] + [WRONG] * 6 + [RIGHT, WRONG]
    full = [RIGHT] * 5 + [WRONG] * 3 + [RIGHT, WRONG]
    runs = [_run(f"a{i}", arm, verdicts[i])
            for arm, verdicts in (("no_artifact", base), ("no_artifact_repeat", repeat),
                                  ("full", full))
            for i in range(10)]
    paired = paired_outcomes(runs)
    floor = paired["noise_floor"]
    assert (floor["n_paired"], floor["added"], floor["degraded"]) == (10, 0.2, 0.1)
    assert floor["draws"] == 1 and floor["ci95_added"] is not None
    assert paired["added"] == 0.5
    assert paired["added_net_of_noise"] == 0.3
    assert paired["degraded"] == 0.1
    assert paired["degraded_within_noise"] is None  # no probe degrades in one arm only


def test_clustered_ci_is_wider_than_treating_paraphrases_as_independent():
    # Each atom's three paraphrases succeed or fail together.
    per_atom = {f"a{i}": [1.0] * 3 if i % 2 else [0.0] * 3 for i in range(10)}
    flat = {f"p{i}": [v] for i, v in enumerate(x for vs in per_atom.values() for x in vs)}
    lo, hi = clustered_ci(per_atom)
    flat_lo, flat_hi = clustered_ci(flat)
    assert hi - lo > flat_hi - flat_lo
    assert clustered_ci({"a": [1.0], "b": [0.0]}) is None


def _clients(seen):
    def answer(prompt, system):
        seen.append(prompt)
        return "x\nconfidence: 0.5", None
    judge = LLMClient(model="b", transport=lambda p, s: (json.dumps({"verdict": RIGHT}), None))
    return LLMClient(model="a", transport=answer), judge


def _one_probe():
    atom = Atom(statement="s", question="Q?", answer="yes", span_ids=("s0001",))
    return [atom], [Probe(atom_id=atom.id, kind="direct", question="Q?", expected="yes")]


def test_neutral_framing_says_the_text_may_be_irrelevant():
    seen: list[str] = []
    answerer, judge = _clients(seen)
    atoms, probes = _one_probe()
    run_measurement(atoms, probes, "DOC", answerer=answerer, judge=judge,
                    concurrency=1, framing="neutral")
    with_context = [p for p in seen if "DOC" in p]
    assert with_context and with_context[0].startswith("Below is a document. It may or may not")
    with pytest.raises(InputError, match="framing"):
        run_measurement(atoms, probes, "DOC", answerer=answerer, judge=judge, framing="odd")


def test_repeat_arm_asks_the_baseline_again_as_a_new_draw(monkeypatch):
    draws: list[tuple[str, int]] = []

    def transport(self, prompt, system, *, accept=None, draw=0):
        draws.append((prompt, draw))
        return "x\nconfidence: 0.5", None

    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    judge = LLMClient(model="b", transport=lambda p, s: (json.dumps({"verdict": RIGHT}), None))
    atoms, probes = _one_probe()
    result = run_measurement(atoms, probes, "DOC", answerer=LLMClient(model="a"), judge=judge,
                             concurrency=1, arms=("no_artifact", "full", "no_artifact_repeat"))
    assert sorted(d for p, d in draws if "DOC" not in p) == [0, 1]
    assert result.paired("lenient")["noise_floor"]["n_paired"] == 1


def test_derived_controls_read_only_the_probes_all_three_arms_answered():
    # c has no full answer, so the floor (taken over a, b, c) and the net rate must not
    # be compared over different probes: over the common a, b the net is 0.5 - 0.5.
    runs = [
        _run("a", "no_artifact", WRONG), _run("a", "full", RIGHT), _run("a", "no_artifact_repeat", WRONG),
        _run("b", "no_artifact", WRONG), _run("b", "full", WRONG), _run("b", "no_artifact_repeat", RIGHT),
        _run("c", "no_artifact", WRONG), _run("c", "full", ERRORED), _run("c", "no_artifact_repeat", RIGHT),
    ]
    paired = paired_outcomes(runs)
    assert paired["noise_floor"]["added"] == pytest.approx(2 / 3, abs=1e-4)
    assert paired["added"] == 0.5
    assert paired["added_net_of_noise"] == 0.0
    assert paired["degraded_within_noise"] is None


def test_derived_controls_are_omitted_when_no_probe_is_in_all_three_arms():
    runs = [
        _run("a", "no_artifact", WRONG), _run("a", "full", RIGHT), _run("a", "no_artifact_repeat", ERRORED),
        _run("b", "no_artifact", WRONG), _run("b", "full", ERRORED), _run("b", "no_artifact_repeat", RIGHT),
    ]
    paired = paired_outcomes(runs)
    assert "noise_floor" in paired
    assert "added_net_of_noise" not in paired
    assert "added_beyond_noise" not in paired
    assert "degraded_within_noise" not in paired


def test_placebo_with_no_overlap_reports_no_rate_rather_than_zero():
    runs = [
        _run("a", "no_artifact", WRONG), _run("a", "full", RIGHT),
        _run("b", "no_artifact", WRONG), _run("b", "placebo", RIGHT),
    ]
    gated = paired_outcomes(runs)["added_over_placebo"]
    assert (gated["n_paired"], gated["count"], gated["rate"], gated["ci95"]) == (0, 0, None, None)


def test_an_errored_placebo_or_repeat_answer_is_not_a_wrong_answer():
    runs = [
        _run("a", "no_artifact", WRONG), _run("a", "full", RIGHT), _run("a", "placebo", ERRORED),
        _run("b", "no_artifact", WRONG), _run("b", "full", RIGHT), _run("b", "placebo", WRONG),
        _run("a", "no_artifact_repeat", ERRORED), _run("b", "no_artifact_repeat", RIGHT),
    ]
    paired = paired_outcomes(runs)
    assert (paired["added_over_placebo"]["n_paired"], paired["added_over_placebo"]["count"]) == (1, 1)
    assert (paired["noise_floor"]["n_paired"], paired["noise_floor"]["added"]) == (1, 1.0)


def _degrading(only_with: int, only_repeat: int, both: int = 0, stable: int = 0,
               wrong_first: int = 0) -> list[ProbeRun]:
    """Probes right at baseline that degrade only with the artifact, only in the repeat, in both
    or in neither, and probes wrong at baseline, right with the artifact and wrong in the repeat."""
    rows = ([(RIGHT, WRONG, RIGHT)] * only_with + [(RIGHT, RIGHT, WRONG)] * only_repeat
            + [(RIGHT, WRONG, WRONG)] * both + [(RIGHT, RIGHT, RIGHT)] * stable
            + [(WRONG, RIGHT, WRONG)] * wrong_first)
    return [_run(f"a{i}", arm, verdict) for i, row in enumerate(rows)
            for arm, verdict in zip(("no_artifact", "full", "no_artifact_repeat"), row, strict=True)]


@pytest.mark.parametrize(("counts", "expected"), [
    ((1, 0, 3), None),         # one signed atom: the test cannot reach 0.05
    ((0, 0, 0, 10), None),     # no atom has a sign: nothing was measured, not a pass
    ((4, 0), None),            # 4 against 0: one-sided p = 0.0625, out of reach of 0.05 at 4 atoms
    ((5, 0), False),           # one-sided p = 0.03125
    ((6, 0), False),           # p = 0.0156
    ((0, 6), True),            # the repeat degrades more: not the artifact's doing
    ((20, 0), False),          # a clear degradation
    ((6, 3), True),            # 6 against 3: one-sided p = 0.25
    ((4, 1), True),            # 4 against 1: one-sided p = 0.19
    ((6, 0, 3, 3, 3), False),  # degraded in both, in neither, or wrong at baseline: not counted
    ((4, 0, 0, 20), None),     # atoms that never degrade carry no sign, however many there are
])
def test_degraded_is_beyond_noise_only_by_a_sign_test_in_the_artifacts_direction(counts, expected):
    # docs/skill-novelty.md: false only when an exact one-sided sign test is below 0.05, null
    # when fewer than 5 atoms have a sign (#2044, review of #2117).
    runs = _degrading(*counts)
    assert paired_outcomes(runs)["degraded_within_noise"] is expected


@pytest.mark.parametrize(("atoms", "expected"), [
    (4, None),   # eight discordant probes but four atom signs: below the 5 the test needs
    (5, False),  # five atoms, every one of them degrades: one-sided p = 0.03125
])
def test_the_wordings_of_one_atom_are_one_sign_of_the_degraded_test(atoms, expected):
    # A direct probe and a paraphrase of one atom fail together (#2044, review of #2117).
    runs = [_run(f"a{i}", arm, verdict, question=kind)
            for i in range(atoms) for kind in ("direct", "paraphrase")
            for arm, verdict in (("no_artifact", RIGHT), ("full", WRONG), ("no_artifact_repeat", RIGHT))]
    assert paired_outcomes(runs)["degraded_within_noise"] is expected


def test_an_atoms_probes_add_up_to_its_sign_whatever_their_order():
    # Each of six atoms has a probe that degrades only with the artifact and one that does not degrade.
    runs = [_run(f"a{i}", arm, verdict, question=q)
            for i in range(6)
            for q, row in (("first", (RIGHT, WRONG, RIGHT)), ("second", (RIGHT, RIGHT, RIGHT)))
            for arm, verdict in zip(("no_artifact", "full", "no_artifact_repeat"), row, strict=True)]
    assert paired_outcomes(runs)["degraded_within_noise"] is False


def test_an_artifact_that_does_nothing_is_rarely_called_degraded_beyond_noise():
    # A/A: each probe passes with a probability uniform on 0.1-0.9, the three arms independent
    # draws of it. The comparison of two counts this replaced was false in 126 of these 300 (#2044).
    seeds, probes = 300, 30
    beyond = 0
    for seed in range(1000, 1000 + seeds):
        rng = random.Random(seed)
        runs = []
        for i in range(probes):
            q = rng.uniform(0.1, 0.9)
            runs += [_run(f"a{i}", arm, RIGHT if rng.random() < q else WRONG)
                     for arm in ("no_artifact", "full", "no_artifact_repeat")]
        beyond += paired_outcomes(runs)["degraded_within_noise"] is False
    assert beyond / seeds <= 0.05 + 2 * math.sqrt(0.05 * 0.95 / seeds)


def _adding(only_with: int, only_repeat: int, both: int = 0, stable: int = 0, right_first: int = 0) -> list[ProbeRun]:
    """Probes wrong at baseline that are right only with the artifact, only in the repeat, in both or in
    neither, and probes right at baseline that degrade only with the artifact."""
    rows = ([(WRONG, RIGHT, WRONG)] * only_with + [(WRONG, WRONG, RIGHT)] * only_repeat
            + [(WRONG, RIGHT, RIGHT)] * both + [(WRONG, WRONG, WRONG)] * stable + [(RIGHT, WRONG, RIGHT)] * right_first)
    return [_run(f"a{i}", arm, verdict) for i, row in enumerate(rows)
            for arm, verdict in zip(("no_artifact", "full", "no_artifact_repeat"), row, strict=True)]


@pytest.mark.parametrize(("counts", "expected"), [
    ((4, 0), None),            # 4 against 0: one-sided p = 0.0625, out of reach of 0.05 at 4 atoms
    ((5, 0), True),            # one-sided p = 0.03125
    ((20, 0), True),
    ((0, 6), False),           # the repeat gains more: not the artifact's doing
    ((6, 3), False),           # 6 against 3: one-sided p = 0.25
    ((4, 1), False),           # 4 against 1: one-sided p = 0.19
    ((6, 0, 3, 3, 3), True),   # gained in both, in neither, or right at baseline: not counted
    ((4, 0, 0, 20), None),     # atoms that never gain carry no sign, however many there are
])
def test_added_is_beyond_noise_only_by_a_sign_test_in_the_artifacts_direction(counts, expected):
    # docs/skill-novelty.md: `added_beyond_noise` is true only when an exact one-sided sign test of the
    # gains is below 0.05, null when fewer than 5 atoms have a sign (#2116)
    paired = paired_outcomes(_adding(*counts))
    assert paired["added_beyond_noise"] is expected


@pytest.mark.parametrize(("atoms", "expected"), [(4, None), (5, True)])
def test_the_wordings_of_one_atom_are_one_sign_of_the_added_test(atoms, expected):
    # eight gained probes of four atoms are four signs, below the 5 the test needs (#2116)
    runs = [_run(f"a{i}", arm, verdict, question=kind)
            for i in range(atoms) for kind in ("direct", "paraphrase")
            for arm, verdict in (("no_artifact", WRONG), ("full", RIGHT), ("no_artifact_repeat", WRONG))]
    assert paired_outcomes(runs)["added_beyond_noise"] is expected


def test_an_atoms_gains_add_up_to_its_sign_whatever_their_order():
    # six atoms each gain on one probe only with the artifact and not on a later one:
    # six signs, not the last probe's (#2116)
    runs = [_run(f"a{i}", arm, verdict, question=q)
            for i in range(6)
            for q, row in (("first", (WRONG, RIGHT, WRONG)), ("second", (WRONG, WRONG, WRONG)))
            for arm, verdict in zip(("no_artifact", "full", "no_artifact_repeat"), row, strict=True)]
    assert paired_outcomes(runs)["added_beyond_noise"] is True


def test_added_beyond_noise_counts_atoms_not_gain_sizes_so_it_can_be_true_beside_a_negative_net():
    # eight atoms gain one probe only with the artifact, one atom gains ten only in the repeat:
    # 8 signs against 1 (one-sided p = 10/512) while the pooled gain is (8 - 10) / 18 (#2116)
    rows = [(f"a{i}", "q0", (WRONG, RIGHT, WRONG)) for i in range(8)]
    rows += [("big", f"q{j}", (WRONG, WRONG, RIGHT)) for j in range(10)]
    runs = [_run(atom, arm, verdict, question=q) for atom, q, row in rows
            for arm, verdict in zip(("no_artifact", "full", "no_artifact_repeat"), row, strict=True)]
    paired = paired_outcomes(runs)
    assert paired["added_net_of_noise"] == round(-2 / 18, 4)
    assert paired["added_beyond_noise"] is True


def test_the_gain_test_and_the_degradation_test_read_their_own_probes():
    # five atoms gain only with the artifact and five degrade only in the repeat: each test sees its own five
    paired = paired_outcomes(_degrading(0, 5, wrong_first=5))
    assert (paired["added_beyond_noise"], paired["degraded_within_noise"]) == (True, True)
    assert paired["added_net_of_noise"] == 0.5


def test_an_artifact_that_does_nothing_is_rarely_called_a_gain_beyond_noise():
    # A/A as above: `added_net_of_noise` is above 0.05 in about a quarter of such runs at 30 probes (#2116)
    seeds, probes = 300, 30
    beyond = 0
    for seed in range(1000, 1000 + seeds):
        rng = random.Random(seed)
        runs = []
        for i in range(probes):
            q = rng.uniform(0.1, 0.9)
            runs += [_run(f"a{i}", arm, RIGHT if rng.random() < q else WRONG)
                     for arm in ("no_artifact", "full", "no_artifact_repeat")]
        beyond += paired_outcomes(runs)["added_beyond_noise"] is True
    assert beyond / seeds <= 0.05 + 2 * math.sqrt(0.05 * 0.95 / seeds)


def test_clustered_ci_has_a_minimum_of_five_atoms_and_a_pinned_interval():
    five = {"a": [1.0], "b": [0.0], "c": [1.0], "d": [1.0], "e": [0.0]}
    assert clustered_ci({k: five[k] for k in "abcd"}) is None
    # 3 hits of 5 atoms: Clopper-Pearson, as scipy.stats.binomtest(3, 5).proportion_ci(method="exact").
    assert clustered_ci(five) == [0.1466, 0.9473]


def test_clustered_ci_weights_by_probes_at_an_effective_size_the_variance_sets():
    # Unequal clusters: the rate is 5 of 9 probes, so atom a weighs three times f; the effective
    # size is neither the 6 atoms nor the 9 probes (it is under 6: the variance, not the atom count, sets it).
    from dokimi.eval.proportion_ci import clopper_pearson

    per_atom = {"a": [1.0, 1.0, 1.0], "b": [0.0, 1.0], "c": [0.0], "d": [0.0], "e": [0.0],
                "f": [1.0]}
    interval = clustered_ci(per_atom)
    assert interval == [0.11, 0.9385]
    assert interval not in ([round(x, 4) for x in clopper_pearson(5 / 9 * 6, 6)],
                            [round(x, 4) for x in clopper_pearson(5, 9)])


class _Stub:
    """Empty stand-ins for the measure result and the probe set that the record reads."""

    runs: list = []
    run_id = "probe-run"
    replayed = False
    with_arm = "full"

    def paired(self, scoring):
        return {}

    def arm_means(self, scoring):
        return {}

    def abstentions(self):
        return {}

    def reversal_resisted(self):
        return None

    def reversal_by_arm(self):
        return {}

    def reversal_paired(self):
        return None

    def confidence_correlation(self):
        return None

    def as_dict(self):
        return {}


def test_probe_record_names_the_framing_it_was_measured_with():
    record = build_probe_record(
        artifact_ref="skill:x", model="m", judge_model="j", probed_bundle=None,
        atoms_bundle=None, probe_set=_Stub(), measure_result=_Stub(), framing="neutral",
    )
    assert record["context_framing"] == "neutral"
    default = build_probe_record(
        artifact_ref="skill:x", model="m", judge_model="j", probed_bundle=None,
        atoms_bundle=None, probe_set=_Stub(), measure_result=_Stub(),
    )
    assert default["context_framing"] == "reference"


def test_a_scorecard_cell_keeps_the_marker_of_its_interval():
    from dokimi.subjects.novelty_track import novelty_cell

    runs = [_run(f"a{i}", arm, verdict) for i in range(8) for arm, verdict in
            (("no_artifact", WRONG), ("full", RIGHT if i < 5 else WRONG))]
    lenient = paired_outcomes(runs)
    cell = novelty_cell({"paired": {"lenient": lenient}})["paired"]["lenient"]
    assert cell["ci_cluster"] == "atom" and cell["ci95_added"] == lenient["ci95_added"]
    older = {k: v for k, v in lenient.items() if k != "ci_cluster"}
    assert novelty_cell({"paired": {"lenient": older}})["paired"]["lenient"]["ci_cluster"] is None


def _arms_of(verdicts_by_arm):
    return [_run(f"a{i}", arm, v) for arm, vs in verdicts_by_arm.items() for i, v in enumerate(vs)]


def test_a_repeat_arm_the_baseline_never_answered_reports_no_floor():
    runs = _arms_of({"no_artifact": [ERRORED], "full": [RIGHT], "no_artifact_repeat": [RIGHT]})
    assert "noise_floor" not in paired_outcomes(runs)


def test_the_floor_interval_counts_wrong_then_right_flips():
    W, R = WRONG, RIGHT
    runs = _arms_of({"no_artifact": [W, W, W, R, W, W, W, R],
                     "no_artifact_repeat": [R, R, R, W, W, W, W, R], "full": [R] * 8})
    floor = paired_outcomes(runs)["noise_floor"]
    assert (floor["added"], floor["degraded"], floor["ci95_added"]) == (0.375, 0.125, [0.0852, 0.7551])


def test_added_over_placebo_carries_the_atom_clustered_interval():
    runs = _arms_of({"no_artifact": [WRONG] * 8, "placebo": [WRONG] * 8,
                     "full": [RIGHT, RIGHT] + [WRONG] * 6})
    gated = paired_outcomes(runs)["added_over_placebo"]
    assert (gated["rate"], gated["ci95"]) == (0.25, [0.0319, 0.6509])


def test_placebo_gated_does_not_measure_the_placebo_against_itself():
    runs = _arms_of({"no_artifact": [WRONG] * 5, "placebo": [RIGHT, WRONG, WRONG, WRONG, WRONG],
                     "full": [RIGHT] * 5})
    assert placebo_gated(runs, baseline_arm="no_artifact", with_arm=PLACEBO_ARM,
                         scoring="lenient") is None
    gated = placebo_gated(runs, baseline_arm="no_artifact", with_arm="full", scoring="lenient")
    assert gated is not None and gated["count"] == 4


def _skill_with_atoms(tmp_path, monkeypatch, seen):
    from dokimi.cli import build_parser

    skill = tmp_path / "s" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: s\ndescription: d\n---\n\n# H\n\n"
                     "Do not enable the legacy driver.\n", encoding="utf-8")
    rows = [{"statement": "The legacy driver must not be enabled.", "kind": "contract",
             "question": "Should the legacy driver be enabled?", "answer": "No.",
             "tags": [], "span_ids": ["s0002"]}]

    def transport(prompt, system=None):
        seen.append(prompt)
        if "Extract the checkable knowledge" in prompt:
            return json.dumps(rows), None
        return json.dumps({"verdict": RIGHT}), None

    real = novelty_cost.client

    def client(model, provider, role, args):
        built = real(model, provider, role, args)
        built.transport = transport
        return built

    monkeypatch.setattr(novelty_cost, "client", client)
    atoms = tmp_path / "atoms.json"
    args = build_parser().parse_args(["content", "novelty", "atoms", "--artifact", f"skill:{skill}",
                                      "--out", str(atoms)])
    args.func(args)
    return build_parser(), f"skill:{skill}", str(atoms)


def test_novelty_probe_measures_and_records_the_framing_its_flag_names(tmp_path, monkeypatch):
    seen: list[str] = []
    parser, artifact, atoms = _skill_with_atoms(tmp_path, monkeypatch, seen)
    out = tmp_path / "p.json"
    args = parser.parse_args(["content", "novelty", "probe", "--artifact", artifact, "--atoms", atoms,
                              "--model", "m-a", "--judge-model", "m-b", "--no-paraphrase",
                              "--no-reversal", "--context-framing", "neutral", "--out", str(out)])
    args.func(args)
    assert any(p.startswith("Below is a document. It may or may not") for p in seen)
    assert not any(p.startswith("Reference material:") for p in seen)
    assert json.loads(out.read_text())["context_framing"] == "neutral"


def test_novelty_analyze_hands_its_framing_flag_to_the_run(tmp_path, monkeypatch):
    from dokimi.cli import build_parser

    skill = tmp_path / "s" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: s\ndescription: d\n---\n\n# H\n\nText.\n", encoding="utf-8")
    seen = []

    def stop(text, config, **kwargs):
        seen.append(config.context_framing)
        raise ValueError("stop")

    # The package re-exports analyze(), which hides the module of the same name.
    monkeypatch.setattr(importlib.import_module("dokimi.novelty.analyze"), "analyze", stop)
    args = build_parser().parse_args(["content", "novelty", "analyze", "--artifact", f"skill:{skill}",
                                      "--context-framing", "neutral"])
    with pytest.raises(SystemExit, match="stop"):
        args.func(args)
    assert seen == ["neutral"]
