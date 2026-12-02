# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A model's miscopy of a token is matched to its file, not read as a missing token (no LLM).

The answers below are the forms seen with Haiku on real repositories: a space after RC,
leading characters dropped, one character dropped, two characters swapped.
"""

from __future__ import annotations

import pytest

from dokimi.repos.reach import SeededFile, _score_row, answer_tokens, classify
from dokimi.repos.reach_tokens import _edits, prose_words
from dokimi.repos.events import convert

KNOWN = {"RCB3E71A", "RC1B9A00", "RCFD1CA3", "RC9E5513", "RCFB94A0", "RC2B6E6C"}


@pytest.mark.parametrize("seen, expected", [
    ("RC FD1CA3", "RCFD1CA3"),   # space after RC
    ("RC1CA3", "RCFD1CA3"),      # leading characters dropped
    ("RC94A0", "RCFB94A0"),
    ("RC3E71A", "RCB3E71A"),     # one character dropped
    ("RC3B71A", "RCB3E71A"),     # two swapped plus one dropped
])
def test_a_miscopy_is_matched_to_the_one_token_it_fits(seen, expected):
    reported, recovered = answer_tokens(f"{seen}\nRC9E5513", KNOWN)
    assert expected in reported
    assert recovered == {expected: seen}


def test_exact_tokens_are_not_reported_as_recovered():
    reported, recovered = answer_tokens("RCB3E71A\nRC1B9A00", KNOWN)
    assert reported == {"RCB3E71A", "RC1B9A00"}
    assert recovered == {}


def test_an_unrelated_token_stays_unknown():
    reported, recovered = answer_tokens("RC6E2A1F", KNOWN)
    assert reported == {"RC6E2A1F"}  # exact form, not a known token: the caller lists it as unknown
    assert recovered == {}


def test_an_ambiguous_miscopy_is_not_matched():
    known = {"RCAA1234", "RCBB1234"}  # both end in 1234
    reported, recovered = answer_tokens("RC1234", known)
    assert recovered == {}
    assert not reported & known


def test_a_token_already_reported_exactly_is_not_matched_again():
    reported, recovered = answer_tokens("RCB3E71A\nRC3E71A", KNOWN)
    assert recovered == {}


def test_classify_reads_a_miscopied_head_as_loaded_and_records_it():
    seeded = SeededFile("AGENTS.md", "RCB3E71A", "RC1B9A00")
    t = convert("text", "RC3E71A\nRC1B9A00")
    row = classify(seeded, t, known=KNOWN)
    assert row["class"] == "loaded"
    assert row["misread"] == ["RC3E71A"]


def test_classify_without_known_tokens_keeps_the_exact_rule():
    seeded = SeededFile("AGENTS.md", "RCB3E71A", "RC1B9A00")
    t = convert("text", "RC3E71A\nRC1B9A00")
    row = classify(seeded, t)
    assert row["class"] == "truncated"
    assert "misread" not in row


@pytest.mark.parametrize("a, b, edits", [
    ("", "ABC", 3), ("ABC", "ABC", 0), ("AB", "BA", 1), ("XA", "AY", 2),
    ("AAA", "A", 2), ("AX", "YA", 2), ("ABCD", "ACBD", 1),
])
def test_edits_counts_an_adjacent_swap_as_one_edit(a, b, edits):
    assert _edits(a, b) == edits


def test_a_known_token_reported_exactly_does_not_also_recover_its_neighbour():
    reported, recovered = answer_tokens("RCAAAAAA", {"RCAAAAAA", "RCAAAAAB"})
    assert reported == {"RCAAAAAA"} and recovered == {}


def test_a_token_miscopied_twice_keeps_the_first_form_seen():
    assert answer_tokens("RC3E71A\nRC B3E71A", KNOWN)[1] == {"RCB3E71A": "RC3E71A"}


def test_three_dropped_characters_are_not_recovered():
    assert answer_tokens("RCCA3", KNOWN) == (set(), {})


def test_a_lead_in_line_before_a_token_on_the_next_line_is_not_prose():
    assert prose_words("Tokens found:\nRCB3E71A") == 0
    assert prose_words("Tokens found:\nRCB3E71A and more") == 2
    assert prose_words("Tokens found:\nnone here") == 4


def test_a_scored_row_carries_recovered_only_when_a_miscopy_was_matched():
    row: dict = {}
    _score_row(row, convert("text", "RCB3E71A"), KNOWN, None)
    assert row["reported"] == ["RCB3E71A"] and "recovered" not in row
    row = {}
    _score_row(row, convert("text", "RC3E71A"), KNOWN, None)
    assert row["reported"] == [] and row["recovered"] == {"RCB3E71A": "RC3E71A"}
