# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The npm and pnpm install rules read a line of repeated options in linear time, with the matches of ``finditer`` (#1841)."""

from __future__ import annotations

import random
from functools import partial

import pytest

from dokimi.external import command_checks
from dokimi.external.command_checks import _findings_in, _unpinned_at
from tests.growth_timing import GROWTH_LIMIT, growth

SCANS = {
    "NPM": command_checks._NPM_SCAN,
    "NPM_REMOVE": command_checks._NPM_REMOVE_SCAN,
    "PNPM": command_checks._PNPM_SCAN,
    "PNPM_REMOVE": command_checks._PNPM_REMOVE_SCAN,
    "PNPM_DLX": command_checks._PNPM_DLX_SCAN,
}

# each rule's repeated phrase: the options of a keyword run into the next keyword
PHRASES = ["--registry npm ", "npm --userconfig ", "pnpm --fetch-timeout ", "pnpm --modules-dir ", "--modules-dir :pnpm "]

CASES = [
    "pnpm --filter pnpm install x",
    "pnpm --filter --filter pnpm install x",
    "npm npm install x",
    "npm --registry 'a npm install x'",
    "npm --registry 'a npm --prefix p install x'",
    "pnpm --filter 'a pnpm add x' --silent",
    "pnpm --filter pnpm --dir x run && pnpm add y",
    "npm --registry r --foo npm i a; npm --tag t i b && npm uninstall c",
    "npm --registry a\\\n install x",
    "npm --registry a\\\n --tag t \\\n install x",
    "pnpm -F \"web app\" -F 'x y' add z",
    'pnpm --dir="a b" --store-dir s remove q',
    "pnpm --package foo dlx bar baz",
    "pnpm --package foo --package pnpm dlx bar; pnpx baz --x",
    "pnpm --filter pnpx dlx x",
    "pnpx pnpm --filter x dlx y",
    "pnpm --x=pnpx y",
    "npm -w a -w npm rm x",
    "npm --registry",
    "npm --registry;npm i x",
    "pnpm --x=pnpm --registry r add y",
    "echo npm --registry npm --registry npm i x",
    "(pnpm --filter x) pnpm -F install",
    "npm i npm i npm i",
    "npm --a npm --b npm --c install d",
    "pnpm -p --filter pnpm dlx",
    "pnpm --package -p pnpm dlx",
]


def _reference(scan: command_checks._OptionScan, text: str) -> list[tuple[tuple[int, int], tuple[str | None, ...]]]:
    return [(m.span(), m.groups()) for m in scan.pattern.finditer(text)]  # the rule itself: finditer over every keyword


def _now(scan: command_checks._OptionScan, text: str) -> list[tuple[tuple[int, int], tuple[str | None, ...]]]:
    return [(m.span(), m.groups()) for m in scan.finditer(text)]


def _random_text(rng: random.Random) -> str:
    words = ["npm", "pnpm", "pnpx", "--registry", "--filter", "--package", "-F", "-p", "--silent", "--x=y", "install",
             "i", "add", "rm", "remove", "dlx", "'q r'", '"s t"', "'", "\\\n", ";", "&&", "|", "\n", "x", "a/b", "-"]
    return "".join(rng.choice(words) + rng.choice([" ", " ", " ", "", "\t"]) for _ in range(rng.randrange(1, 25)))


@pytest.mark.parametrize("name", SCANS)
def test_the_scan_matches_what_finditer_matches(name):
    scan = SCANS[name]
    for text in CASES:
        assert _now(scan, text) == _reference(scan, text), text


@pytest.mark.parametrize("name", SCANS)
def test_the_scan_matches_finditer_on_random_lines(name):
    scan, rng = SCANS[name], random.Random(1841)
    found = 0
    for _ in range(3000):
        text = _random_text(rng)
        expected = _reference(scan, text)
        found += bool(expected)
        assert _now(scan, text) == expected, text
    assert found > 40  # the lines do reach the rules' subcommands


def test_a_start_inside_a_quoted_value_is_not_skipped():
    [m] = SCANS["NPM"].finditer("npm --registry 'a npm install x'")
    assert m.span() == (18, 32) and m.group(0) == "npm install x'"


@pytest.mark.parametrize(("script", "covered"), [
    ("npm install -w pkg typescript@5.9.3", False),  # npm's -w names a workspace: the install is elsewhere
    ("pnpm add -w typescript@5.9.3", True),  # pnpm's -w is the workspace root flag: the install is here
    ("npm install typescript@5.9.3\nnpm uninstall -w pkg typescript", True),  # the removal is elsewhere
    ("npm install typescript@5.9.3\npnpm remove -w typescript", False),  # the removal is here
])
def test_the_scans_tell_npm_from_pnpm_when_a_later_npx_is_covered(script, covered):
    found = any("npx tsc" in msg for _, msg in _findings_in([("run.sh", script + "\nnpx tsc\n")]))
    assert found is not covered


@pytest.mark.parametrize("phrase", PHRASES)
def test_repeated_options_are_read_in_linear_time(phrase):
    ratio, found = growth(lambda k: partial(_unpinned_at, phrase * k), 50)
    assert ratio < GROWTH_LIMIT
    assert found == []  # no subcommand follows the options
