# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""All-vs-all routing: two skills that take each other's queries are a boundary, with the shared terms."""

from __future__ import annotations

import json

from dokimi.commands.novelty_routing_report import print_attractors
from dokimi.novelty.all_vs_all import all_vs_all
from dokimi.novelty.boundaries import boundaries, boundary_line
from dokimi.novelty.client import LLMClient
from dokimi.novelty.routing import Candidate

BUILD = Candidate(name="sycl-build-debug",
                  description="Debug SYCL build failures: compiler flags, link errors, runtime errors")
MKL = Candidate(name="onemkl-sycl",
                description="oneMKL SYCL library calls; link errors and runtime errors of oneMKL")
TBB = Candidate(name="onetbb", description="Parallel loops with oneTBB task arenas")
QUERIES = {
    "sycl-build-debug": ["link errors after upgrading", "runtime errors when the program starts",
                         "compiler flags for sycl build"],
    "onemkl-sycl": ["onemkl gemm call signature", "link errors with onemkl"],
    "onetbb": ["parallel loops arenas"],
}


def test_two_skills_sharing_queries_are_a_boundary_naming_the_shared_terms():
    result = all_vs_all([BUILD, MKL, TBB], QUERIES)
    [row] = result["lexical"]["boundaries"]
    assert row["skills"] == ["onemkl-sycl", "sycl-build-debug"]
    assert row["picks"]["sycl-build-debug->onemkl-sycl"] == 2
    assert {"link", "errors", "runtime", "sycl"} <= set(row["shared_terms"])
    assert "onetbb" not in str(result["lexical"]["boundaries"])


def test_one_stray_pick_or_a_low_rate_is_no_boundary():
    descriptions = {"a": "alpha errors", "b": "beta errors"}
    assert boundaries({"a": {"b": 1}, "b": {"b": 3}}, descriptions, []) == []  # one pick
    assert boundaries({"a": {"a": 18, "b": 2}, "b": {"b": 10}}, descriptions, []) == []  # 10% of a
    [row] = boundaries({"a": {"a": 2, "b": 2}, "b": {"b": 4}}, descriptions, [])
    assert row["rates"] == {"a->b": 0.5, "b->a": 0.0} and row["shared_terms"] == ["errors"]


def test_a_tied_group_is_not_a_boundary():
    descriptions = {"a": "same words", "b": "same words"}
    assert boundaries({"a": {"b": 3}, "b": {"a": 3}}, descriptions, [["a", "b"]]) == []


def test_the_report_prints_the_boundary_and_the_fix(capsys):
    print_attractors(all_vs_all([BUILD, MKL, TBB], QUERIES))
    out = capsys.readouterr().out
    line = next(ln for ln in out.splitlines() if "boundary" in ln)
    assert line.startswith("lexical: boundary onemkl-sycl / sycl-build-debug:")
    assert "both descriptions say:" in line and "errors" in line and "`acceptable`" in line


def test_the_model_arm_gets_boundaries_too():
    def transport(prompt: str, system: str | None):
        lines = prompt.split("TOOLS:", 1)[1].strip().splitlines()
        return json.dumps({"pick": next(i + 1 for i, line in enumerate(lines) if "sycl-build-debug" in line)}), None
    result = all_vs_all([BUILD, MKL, TBB], QUERIES, client=LLMClient(model="m", role="selector", transport=transport))
    [row] = result["model"]["boundaries"]
    assert row["skills"] == ["onemkl-sycl", "sycl-build-debug"]


def test_the_report_prints_at_most_five_boundaries_per_arm(capsys):
    result = all_vs_all([BUILD, MKL, TBB], QUERIES)
    result["lexical"]["boundaries"] *= 7
    print_attractors(result)
    assert sum(" boundary " in ln for ln in capsys.readouterr().out.splitlines()) == 5


def _always_mkl(prompt: str, system: str | None):
    lines = prompt.split("TOOLS:", 1)[1].strip().splitlines()
    return json.dumps({"pick": next(i + 1 for i, line in enumerate(lines) if "onemkl-sycl" in line)}), None


def test_repeats_of_one_crossed_query_are_not_two_crossed_queries():
    queries = {"sycl-build-debug": ["link errors after upgrading"], "onemkl-sycl": ["onemkl gemm call signature"]}
    for repeats in (1, 2):
        client = LLMClient(model="m", role="selector", transport=_always_mkl)
        result = all_vs_all([BUILD, MKL], queries, client=client, repeats=repeats)
        assert result["model"]["confusion"]["sycl-build-debug"] == {"onemkl-sycl": repeats}
        assert result["model"]["boundaries"] == []
    assert "_calls" not in result["model"]


def test_a_boundary_counts_distinct_queries_and_the_line_says_calls_for_repeats():
    queries = {"sycl-build-debug": ["link errors after upgrading", "runtime errors when it starts"],
               "onemkl-sycl": ["onemkl gemm call signature"]}
    client = LLMClient(model="m", role="selector", transport=_always_mkl)
    result = all_vs_all([BUILD, MKL], queries, client=client, repeats=3)
    [row] = result["model"]["boundaries"]
    assert row["picks"]["sycl-build-debug->onemkl-sycl"] == 6
    assert row["queries"]["sycl-build-debug->onemkl-sycl"] == 2
    line = boundary_line("model", row, unit="calls")
    assert "0 of onemkl-sycl's calls went to sycl-build-debug, 6 of sycl-build-debug's to onemkl-sycl" in line


def test_the_threshold_is_compared_unrounded_and_only_the_reported_rate_is_rounded():
    descriptions = {"a": "alpha errors", "b": "beta errors"}
    assert boundaries({"a": {"a": 3751, "b": 1250}, "b": {"b": 1}}, descriptions, []) == []  # 24.995%
    [row] = boundaries({"a": {"a": 3750, "b": 1250}, "b": {"b": 1}}, descriptions, [])
    assert row["rates"]["a->b"] == 0.25


def test_a_pick_listed_as_acceptable_is_no_crossing():
    acceptable = {"sycl-build-debug": {q: ["onemkl-sycl"] for q in QUERIES["sycl-build-debug"]}}
    assert all_vs_all([BUILD, MKL, TBB], QUERIES)["lexical"]["boundaries"]
    result = all_vs_all([BUILD, MKL, TBB], QUERIES, acceptable=acceptable)
    assert result["lexical"]["boundaries"] == []
