# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The Markdown novelty report agrees with the gate on whether 0 conflicting atoms was checked."""

import sys

import pytest

from dokimi.gate.novelty_gate import uncleared_conflicts
from dokimi.novelty.report import (
    _capped_at,
    cap_warning,
    coverage_reach,
    floored_percent,
    render_novelty_markdown,
)


def _artifact(**overrides):
    artifact = {
        "artifact": {"ref": "skill:skills/accel-tuning", "kind": "skill", "tokens": 900},
        "model": "m",
        "provider": "openai",
        "judge_model": "j",
        "atoms": {"n": 60, "n_probed": 60, "sampling": "all"},
        "paired": {"lenient": {"added": 0.4, "redundant": 0.5, "degraded": 0.0,
                               "still_missing": 0.1, "n_paired": 60}},
        "k0": {"lenient": 0.5},
        "categories": {"harmful_conflicting": 0, "novel_useful": 30},
        "conflicts": [],
        "conflict_coverage": {"pairs_compared": 1770, "pairs_total": 1770},
        "spans": {"capped_atom_set": False},
    }
    artifact.update(overrides)
    return artifact


@pytest.mark.parametrize("artifact", [
    _artifact(),
    # written before conflict_coverage existed, over an uncapped atom set: the old reading
    {k: v for k, v in _artifact().items() if k != "conflict_coverage"},
], ids=["fully-checked", "no-coverage-record"])
def test_a_zero_the_gate_clears_reads_as_zero(artifact):
    markdown = render_novelty_markdown(artifact)
    assert "| harmful_conflicting | 0 |" in markdown
    assert "Conflicts not cleared" not in markdown and "Conflicts first" not in markdown


@pytest.mark.parametrize("overrides, reason", [
    ({"conflict_coverage": {"pairs_compared": 970, "pairs_total": 1770}},
     "The conflict check compared 970 of 1770 atom pairs"),
    ({"spans": {"capped_atom_set": True, "n_atoms_indexed": 300}}, "The atom set was capped (300 indexed)"),
    ({"conflict_coverage": {"pairs_total": 1770}}, "The conflict_coverage record is malformed"),
    # Since #371 a capped run indexes every atom (`capped_atom_set` false); its conflicts are sampled.
    ({"extraction": {"sampled": {"atoms": 60, "of": 200, "rule": "cap-spread"}}},
     "The conflict check compared the cap's sample of 60 of the 200 extracted atoms"),
])
@pytest.mark.outcome("cjm-novelty-uncleared-conflicts")
def test_a_zero_the_gate_does_not_clear_is_not_shown_as_zero(overrides, reason):
    markdown = render_novelty_markdown(_artifact(**overrides))
    assert f"> **Conflicts not cleared.** {reason}" in markdown
    assert "| harmful_conflicting | not measured (0 found) |" in markdown
    assert "| harmful_conflicting | 0 |" not in markdown


def test_found_conflicts_lead_whatever_the_coverage():
    markdown = render_novelty_markdown(_artifact(
        categories={"harmful_conflicting": 2, "novel_useful": 30},
        conflicts=[{"a": 1, "b": 2}], conflict_coverage={"pairs_compared": 970, "pairs_total": 1770}))
    assert "> **Conflicts first: 2 conflicting atoms, 1 pairs.**" in markdown
    assert "Conflicts not cleared" not in markdown
    assert "| harmful_conflicting | 2 |" in markdown


@pytest.mark.parametrize("cost, line", [
    ({"llm_calls": 2, "input_tokens": 200, "output_tokens": 20, "usd": 0.02},
     "Cost: 2 LLM calls, 200 in / 20 out, usd 0.02."),
    ({"llm_calls": 3, "input_tokens": 10, "output_tokens": 1, "usd": 0.001, "replayed_calls": 1},
     "Cost: 3 LLM calls, 10 in / 1 out, usd 0.001, 1 replayed from the cache and not counted."),
], ids=["live", "replayed"])
def test_the_cost_line_names_replayed_calls_only_when_there_are_some(cost, line):
    assert line in render_novelty_markdown(_artifact(cost=cost)).splitlines()


SAMPLED = {"atoms": 25, "of": 61, "rule": "cap-spread"}


def test_a_spread_run_says_how_many_atoms_it_probed_spread_over_the_whole_input():
    assert cap_warning({"sampled": SAMPLED, "unread_span_ids": []}) == (
        "atom extraction read the whole input, and the atom cap probes 25 of the input's 61 atoms, "
        "spread over all of it (a stride of 2.44 atoms in document order): rates are estimated from "
        "that sample; pass --all-atoms to probe every atom")
    assert coverage_reach({"reached": None, "sampled": SAMPLED}) == (
        "went into the input", "; the cap probed 25 of the input's 61 atoms, spread over all of it "
        "(a stride of 2.44 atoms in document order)")
    header = _capped_at({"extraction": {"reached": None, "sampled": SAMPLED}})
    assert header == (" Extraction read the whole input; the atom cap probed 25 of the input's 61 "
                      "atoms, spread over all of it (a stride of 2.44 atoms in document order).")
    assert "opening" not in header


def test_an_uncapped_record_says_the_words_were_measured_and_adds_no_header():
    assert coverage_reach({"reached": None, "sampled": None}) == ("were measured", "")
    assert _capped_at({"extraction": {"reached": None, "sampled": None}}) == ""


def test_an_old_cap_that_stopped_on_the_last_span_does_not_say_the_atoms_come_from_the_opening():
    # A `cap-per-artifact` artifact, written before the spread rule: `reached`, no `sampled`.
    end = {"last_span": "s0010", "spans": 10, "of": 10, "tokens_share": 1.0}
    assert coverage_reach({"reached": end}) == (
        "went into the input", "; the capped atoms reach the input's last span, and the cap dropped any atoms "
        "past it")
    assert "opening" not in _capped_at({"extraction": {"reached": end}})


def test_an_old_cap_that_stopped_inside_the_input_still_says_the_rates_describe_the_opening():
    inside = {"last_span": "s0002", "spans": 2, "of": 5, "tokens_share": 0.3571}
    assert coverage_reach({"reached": inside}) == (
        "went into the input", "; the capped atoms come from the first 35% of the input's tokens")
    assert _capped_at({"extraction": {"reached": inside}}) == (
        " The atom cap stopped extraction at span s0002 (2 of the input's 5 spans, 35% of its tokens): the "
        "atoms come from the opening of the input, not all of it.")


def test_an_old_artifact_with_a_reach_renders_its_header_as_before():
    artifact = _artifact(atoms={"n": 1, "n_probed": 1, "sampling": "cap-per-artifact:1"},
                         extraction={"reached": {"last_span": "s0002", "spans": 2, "of": 5,
                                                 "tokens_share": 0.3571}})
    assert ("1 atoms (cap-per-artifact:1), 1 probed. The atom cap stopped extraction at span "
            "s0002 (2 of the input's 5 spans, 35% of its tokens): the atoms come from the "
            "opening of the input, not all of it.") in render_novelty_markdown(artifact)


@pytest.mark.parametrize("share, shown", [
    (0.9999, "99%"),  # one span short of the end: floored, never rounded up to 100%
    (0.0001, "<1%"),  # a reach above zero is never 0%
])
def test_an_old_reach_share_is_floored_not_rounded(share, shown):
    assert floored_percent(share) == shown


def test_a_cap_met_on_the_last_span_leaves_the_zero_uncleared_without_naming_an_opening():
    # Every pair compared and no harmful atom: the cap alone leaves the 0 uncleared.
    end = {"last_span": "s0010", "spans": 10, "of": 10, "tokens_share": 1.0}
    artifact = _artifact(spans={"capped_atom_set": True, "n_atoms_indexed": 30},
                         extraction={"reached": end})
    assert uncleared_conflicts(artifact) == (
        "the atom set was capped (30 indexed), so 0 conflicts among the capped atoms is not a "
        "cleared check of the artifact")
    markdown = render_novelty_markdown(artifact)
    assert "the atoms reach the input's last span" in markdown
    assert ("> **Conflicts not cleared.** The atom set was capped (30 indexed), so 0 conflicts "
            "among the capped atoms") in markdown
    assert "opening" not in markdown


def _novelty_cmd_args(*argv):
    from dokimi.cli import build_parser

    return build_parser().parse_args(["content", "novelty", *argv])


@pytest.mark.parametrize("fmt", ["md", "html"])
def test_view_writes_a_lone_surrogate_in_the_artifact_ref_as_a_question_mark(tmp_path, fmt):
    from dokimi.artifacts import save_artifact
    from dokimi.novelty.atoms import save_atoms
    from dokimi.novelty.spans import segment
    from tests.test_novelty_cli import _minimal_artifact

    atoms_path, novelty_path = tmp_path / "atoms.json", tmp_path / "novelty.json"
    save_atoms([], segment("# H\n\nText.\n"), atoms_path)
    save_artifact("novelty", {**_minimal_artifact(), "artifact": {
        "kind": "skill", "ref": "n\ud800", "ref_digest": None, "tokens": 10}}, novelty_path)
    out = tmp_path / "view" / f"annotated.{fmt}"
    args = _novelty_cmd_args("view", "--novelty", str(novelty_path), "--atoms", str(atoms_path),
                             "--format", fmt, "--out", str(out))
    args.func(args)
    assert "n?" in out.read_text(encoding="utf-8")


@pytest.mark.parametrize(("ref", "model", "written"), [
    ("n\ud800", "m", "novelty.v1.md"),
    ("skill:x", "n\ud800", "annotated.html"),
], ids=["report-ref", "annotated-title"])
def test_analyze_writes_a_lone_surrogate_in_its_markdown_as_a_question_mark(
        tmp_path, monkeypatch, ref, model, written):
    from types import SimpleNamespace

    from tests.test_novelty_analyze import SKILL
    from tests.test_novelty_cli import _minimal_artifact

    skill = tmp_path / "skill"
    skill.mkdir()
    (skill / "SKILL.md").write_text(SKILL, encoding="utf-8")
    artifact = {**_minimal_artifact(), "provider": "openai",
                "artifact": {"kind": "skill", "ref": ref, "ref_digest": None, "tokens": 10}}
    result = SimpleNamespace(artifact=artifact, attributions=[], partial=False,
                             measure_result=SimpleNamespace(runs=[], failed_calls=[]))
    monkeypatch.setattr("dokimi.novelty.cost.clients", lambda args: (
        SimpleNamespace(model="extractor", provider="openai"), SimpleNamespace(model=model, provider="openai"),
        SimpleNamespace(model="judge", provider="openai")))
    # The package re-exports `analyze` as the function, which shadows the submodule's name.
    monkeypatch.setattr(sys.modules["dokimi.novelty.analyze"], "analyze", lambda *a, **k: result)
    # The atom files are not what this test reads; the fake result has no atoms to write.
    for saver in ("save_atom_verdicts", "save_run_atoms"):
        monkeypatch.setattr(f"dokimi.novelty.atom_verdicts.{saver}", lambda result, out, **k: out.parent / "atoms.json")
    out_dir = tmp_path / "out"
    args = _novelty_cmd_args("analyze", "--artifact", f"skill:{skill}", "--out-dir", str(out_dir))
    args.func(args)
    assert "n?" in (out_dir / written).read_text(encoding="utf-8")
