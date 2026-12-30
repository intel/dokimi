# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2130, folded #2131: ``run_{fast,slow}`` is one identifier claim, each alternative judged as the name alone.

Contract: repo-evaluation-contract.md, section 8, "A name with a `{a,b}` brace".
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repo_eval_fixture import cli_parser

MANIFEST = ".github/dokimi/repo.yaml"
TREE = {MANIFEST: "schema: repo_manifest.v1\nid: toy\nguidance: {instructions: all}\n",
        "m.py": "def run_fast(): pass\ndef run_quick(): pass\n"}
STRICT = {".github/dokimi/scan.toml": 'identifiers = "fail"\n'}
MISSING = "run_slow: `run_slow` not found in tracked non-doc files"


def _scan(root: Path, capsys, agents: str, files: dict[str, str]) -> tuple[int, list[tuple[str, str, str]]]:
    """The exit code of ``repo scan --fail-on fail`` and its claims, all of them identifiers: ``(claim, status, why)``."""
    for rel, text in {**TREE, "AGENTS.md": agents, **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest", MANIFEST, "--json", "--fail-on", "fail"])
    code = 0
    try:
        args.func(args)
    except SystemExit as stop:
        code = int(stop.code or 0)
    claims = json.loads(capsys.readouterr().out)["data"]["claims"]
    assert {c["kind"] for c in claims} <= {"identifier"}
    return code, [(c["claim"], c["status"], c["why"]) for c in claims]


@pytest.mark.parametrize("span, claim", [
    ("run_{fast,slow}", "run_{fast,slow}"), ("run_{fast, slow}", "run_{fast, slow}"), ("run_{fast,slow}()", "run_{fast,slow}")])
def test_a_missing_alternative_fails_the_claim_and_is_named(tmp_path, capsys, span, claim):
    assert _scan(tmp_path, capsys, f"Call `{span}`.\n", STRICT) == (1, [(claim, "fail", MISSING)])


def test_a_brace_whose_names_are_all_defined_is_ok(tmp_path, capsys):
    agents = "Call `run_{fast,quick}` or `ns::{run_fast,run_quick}`.\n"
    code, got = _scan(tmp_path, capsys, agents, STRICT)
    assert (code, [g[:2] for g in got]) == (0, [("run_{fast,quick}", "ok"), ("ns::{run_fast,run_quick}", "ok")])


def test_the_default_setting_reads_a_missing_alternative_as_a_bare_name(tmp_path, capsys):
    code, [(_, status, why)] = _scan(tmp_path, capsys, "Call `run_{fast,slow}`.\n", {})
    assert (code, status) == (0, "unresolved_identifier")
    assert why.startswith(MISSING + "; a bare name may be external")


def test_a_missing_all_caps_alternative_is_unresolved(tmp_path, capsys):
    code, [(_, status, why)] = _scan(tmp_path, capsys, "Set `MKL_{NUM,DYN}`.\n", {**STRICT, "a.py": "MKL_NUM = 1\n"})
    assert (code, status) == (0, "unresolved") and why.startswith("MKL_DYN: ")


@pytest.mark.parametrize("span", [
    "{foo_bar, baz_qux}", "{foo_bar,baz_qux}()", "run_{fast}", "run_{,slow}", "run_{fast,{slow,quick} x}", "{snake,camel}_case", "run_{fast,slow}[0]", "a {run_x,run_y}",
    "run_{" + ",".join(f"n{i}" for i in range(17)) + "}",
], ids=["a set", "a set called", "no comma", "an alternative that is no name", "a blank after a nested brace", "a convention", "an index", "text before", "past the cap"])
def test_a_brace_that_spells_no_names_gives_no_claim(tmp_path, capsys, span):
    assert _scan(tmp_path, capsys, f"Text `{span}` here.\n", STRICT) == (0, [])


def test_an_alternative_that_names_a_file_a_directory_or_a_builtin_is_settled_as_alone(tmp_path, capsys):
    files = {**STRICT, "bench/bench_fft.py": "", "ex/bench_blas/README.md": "x\n"}
    code, got = _scan(tmp_path, capsys, "`bench_{fft,blas}` `{Import,Unicode}Error` `bench_{fft,gone}`\n", files)
    assert got[:2] == [("bench_{fft,blas}", "ok_stem", "`bench_fft` names bench/bench_fft.py (no extension)"),
                       ("{Import,Unicode}Error", "ok_builtin", "`ImportError` is a Python builtin")]
    assert (code, got[2][:2]) == (1, ("bench_{fft,gone}", "fail")) and got[2][2].startswith("bench_gone: ")


def test_a_brace_of_a_file_stem_and_a_name_of_the_code_is_ok(tmp_path, capsys):
    code, got = _scan(tmp_path, capsys, "`run_{fast,all}`\n", {**STRICT, "bin/run_all.sh": ""})
    assert (code, got[0][:2]) == (0, ("run_{fast,all}", "ok"))


def test_an_ignore_pattern_matches_the_brace_as_written(tmp_path, capsys):
    toml = 'identifiers = "fail"\n[[ignore]]\npattern = "run_{fast, slow}"\nreason = "planned"\n'
    code, got = _scan(tmp_path, capsys, "`run_{fast, slow}`\n", {".github/dokimi/scan.toml": toml})
    assert (code, got[0][1]) == (0, "unresolved_ignored")
