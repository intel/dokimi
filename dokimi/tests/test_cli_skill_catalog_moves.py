# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Content and #94 M2 moves print the new command for every retired path.

Every old path answers with ``moved: dokimi <new argv>`` and exits 2 without running anything.
Every new path is a live parser, and the route table lists it.
"""

from __future__ import annotations

import argparse
import pathlib
import re
import shlex

import pytest

from dokimi import cli_routes
from dokimi.cli import build_parser, parse_args

# (old argv, new argv): the content and #94 M2 moves.
# `library list|show`, `subjects list|show` and `repo tasks replay` moved in M3 (see test_cli_m3_moves.py).
MOVES = [
    (("novelty", "analyze"), ("content", "novelty", "analyze")),
    (("novelty", "atoms"), ("content", "novelty", "atoms")),
    (("novelty", "probe"), ("content", "novelty", "probe")),
    (("novelty", "items"), ("content", "novelty", "items")),
    (("novelty", "view"), ("content", "novelty", "view")),
    (("novelty", "shorten"), ("content", "shorten")),
    (("skill", "shorten"), ("content", "shorten")),
    *[(("skill", "novelty", leaf), ("content", "novelty", leaf))
      for leaf in ("analyze", "atoms", "probe", "ground", "items", "view", "retest")],
    (("catalog", "scan"), ("catalog", "check")),
    (("library", "intents"), ("catalog", "intents")),
    (("context", "consistency"), ("trace", "consistency")),
    (("context", "prefilter"), ("trace", "prefilter")),
    (("dataset", "export"), ("data", "export")),
    (("ingest", "docling"), ("data", "import", "docling")),
]

# A retired group name points at the new group.
GROUP_MOVES = [
    (("skill", "novelty"), ("content", "novelty")),
    (("dataset",), ("data", "export")),
    (("ingest",), ("data", "import")),
]


def _is_leaf(parser: argparse.ArgumentParser) -> bool:
    return not any(isinstance(a, argparse._SubParsersAction) for a in parser._actions)


def _parser_at(path: tuple[str, ...]) -> argparse.ArgumentParser | None:
    """The parser of argv ``path`` in the built CLI, or None when no such route is registered."""
    parser = build_parser()
    for word in path:
        sub = next(
            (a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None
        )
        if sub is None or word not in sub.choices:
            return None
        parser = sub.choices[word]
    return parser


@pytest.mark.parametrize(("old", "new"), MOVES + GROUP_MOVES)
def test_old_path_tombstones_with_the_new_argv(old, new, capsys):
    argv = [*old, "some-arg", "--flag"]
    with pytest.raises(SystemExit) as exc:
        parse_args(argv)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    rest = ["--root", "some-arg", "--flag", "--kind", "skills", "--format", "json"] if old == ("catalog", "scan") else [
        "some-arg", "--flag"
    ]
    assert err.startswith("moved: dokimi " + shlex.join([*new, *rest])), err


@pytest.mark.parametrize(("old", "new"), MOVES + GROUP_MOVES)
def test_old_path_is_not_a_live_route(old, new):
    assert _parser_at(old) is None


@pytest.mark.parametrize(("old", "new"), MOVES)
def test_new_path_is_a_live_leaf(old, new):
    parser = _parser_at(new)
    assert parser is not None and _is_leaf(parser), f"{' '.join(new)} is not a leaf"
    assert cli_routes.moved_argv(list(new)) is None, f"{' '.join(new)} tombstones itself"
    assert cli_routes._leaf(new) is not None, f"{' '.join(new)} is not in the route table"


@pytest.mark.parametrize(("old", "new"), MOVES)
def test_new_path_shows_help(old, new, capsys):
    with pytest.raises(SystemExit) as exc:
        parse_args([*new, "--help"])
    assert exc.value.code == 0
    assert "usage: dokimi " + " ".join(new) in capsys.readouterr().out


@pytest.mark.parametrize(("old_options", "root", "kind", "is_json", "fmt"), [
    ([], ".", "skills", False, "json"),
    (["--root=skills", "--kind", "tasks"], "skills", "tasks", False, "json"),
    (["skills", "--json"], "skills", "skills", True, "text"),
    (["--json", "skills"], "skills", "skills", True, "text"),
    (["--roo", "other", "--ki", "tasks", "--fo", "text"], "other", "tasks", False, "text"),
    (["--", "--skills"], "--skills", "skills", False, "json"),
])
def test_legacy_catalog_scan_prints_a_parseable_command(old_options, root, kind, is_json, fmt, capsys):
    with pytest.raises(SystemExit) as exc:
        parse_args(["catalog", "scan", *old_options])
    assert exc.value.code == 2
    moved = shlex.split(capsys.readouterr().err.removeprefix("moved: "))
    args = parse_args(moved[1:])
    assert (args.root, args.kind, args.json, args.format) == (root, kind, is_json, fmt)


STAYING = [
    ("skill", "routing"),
    ("tools", "preference"),
    ("data", "schema", "show"),
]


@pytest.mark.parametrize("path", STAYING, ids=[" ".join(path) for path in STAYING])
def test_groups_that_stay_keep_their_live_leaves(path, capsys):
    with pytest.raises(SystemExit) as exc:
        parse_args([*path, "--help"])
    assert exc.value.code == 0
    assert "usage: dokimi " + " ".join(path) in capsys.readouterr().out


def test_the_retired_roots_are_gone_from_the_parser():
    # Test-narrowed: context trace is a live route again.
    top = next(a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction))
    for root in ("dataset", "ingest"):
        assert root not in top.choices
        assert root not in {r.name for r in cli_routes.ROOTS}


@pytest.mark.parametrize(
    "argv",
    [["skill"], ["content"], ["content", "novelty"], ["context"], ["trace"], ["data"], ["data", "import"]],
    ids=lambda argv: " ".join(argv),
)
def test_the_new_groups_require_a_subcommand(argv):
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(argv)
    assert exc.value.code == 2


def test_new_roots_sit_in_their_sections():
    sections = {root.name: root.section for root in cli_routes.ROOTS}
    assert sections["skill"] == "Subjects"
    assert sections["content"] == "Analysis and data"
    assert sections["trace"] == "Analysis and data"
    assert sections["data"] == "Analysis and data"


def test_tombstones_are_consistent():
    assert cli_routes.tombstone_problems() == []


# Pages and comments that tell a reader what to run: a retired name there sends them to a tombstone.
RUNNABLE_DOCS = [
    "docs/methodology.md",
    "docs/context-window.md",
    "docs/session-prefilter.md",
    "docs/repo-evaluation-contract.md",
    "tests/data/cli_flags_allowlist.txt",
]
RETIRED_NAMES = re.compile(r"\bcontext (prefilter|consistency)\b|\bdataset export\b")


def test_docs_name_the_new_commands_not_the_retired_ones():
    # Test-narrowed: context trace is documented as a live route.
    project = pathlib.Path(__file__).resolve().parents[1]
    hits = [
        f"{rel}:{number}: {line.strip()}"
        for rel in RUNNABLE_DOCS
        for number, line in enumerate((project / rel).read_text(encoding="utf-8").splitlines(), 1)
        if RETIRED_NAMES.search(line)
    ]
    assert hits == []
