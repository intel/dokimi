# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Every option and positional of the CLI tree has help text (#94, Q15).

The walk covers every parser of ``dokimi.cli.build_parser()``. An action with no help fails
unless its command and primary option (or positional name) are in ``DEFERRED``. The rows cover
the model and judge family that #1197 owns and the remaining input and output renames.
``argparse.SUPPRESS`` tombstones stay hidden. Remove a row when its command or option
is removed or when it gains help.
"""

from __future__ import annotations

import argparse

import pytest

from dokimi import cli

_MODEL = "model/judge family, #1197"
_OUTPUT = "output family, renamed by the output sibling"
_INPUT = "inputs family, renamed by the inputs sibling"

DEFERRED: dict[tuple[str, str], str] = {
    ("answers generate", "--provider"): _MODEL,
    ("arms matrix-run", "--judge-provider"): _MODEL,
    ("arms matrix-run", "--provider"): _MODEL,
    ("arms plugin-delta", "--out-md"): _OUTPUT,
    ("arms run", "--judge-provider"): _MODEL,
    ("arms run", "--provider"): _MODEL,
    ("benchmark batch", "--judge-provider"): _MODEL,
    ("benchmark batch", "--model"): _MODEL,
    ("benchmark batch", "--provider"): _MODEL,
    ("benchmark preflight", "--judge-provider"): _MODEL,
    ("benchmark preflight", "--model"): _MODEL,
    ("benchmark preflight", "--provider"): _MODEL,
    ("benchmark run", "--judge-provider"): _MODEL,
    ("benchmark run", "--model"): _MODEL,
    ("benchmark run", "--provider"): _MODEL,
    ("catalog novelty", "--extract-provider"): _MODEL,
    ("catalog novelty", "--provider"): _MODEL,
    ("catalog routing", "--provider"): _MODEL,
    ("delivery scan", "--provider"): _MODEL,
    ("docs check", "--out-md"): _OUTPUT,
    ("docs check", "--root"): _INPUT,
    ("docs compare", "--out-md"): _OUTPUT,
    ("eval judge validate", "--judge-provider"): _MODEL,
    ("eval judge wording", "--judge-provider"): _MODEL,
    ("eval personas discover", "--provider"): _MODEL,
    ("eval questions analyze", "--provider"): _MODEL,
    ("eval questions generate", "--provider"): _MODEL,
    ("eval questions refine", "--fill-model"): _MODEL,
    ("eval questions refine", "--fill-provider"): _MODEL,
    ("eval questions review", "--model"): _MODEL,
    ("eval questions review", "--provider"): _MODEL,
    ("eval score checklist", "--judge-provider"): _MODEL,
    ("eval score pairwise", "--escalate-provider"): _MODEL,
    ("eval score pairwise", "--judge-provider"): _MODEL,
    ("eval score panel", "--provider"): _MODEL,
    ("eval score pointwise", "--judge-provider"): _MODEL,
    ("eval score reference", "--judge-provider"): _MODEL,
    ("evaluate", "--judge-provider"): _MODEL,
    ("evaluate", "--provider"): _MODEL,
    ("explore run", "--model"): _MODEL,
    ("skill novelty analyze", "--extract-provider"): _MODEL,
    ("skill novelty analyze", "--provider"): _MODEL,
    ("skill novelty atoms", "--extract-model"): _MODEL,
    ("skill novelty atoms", "--provider"): _MODEL,
    ("skill novelty probe", "--extract-provider"): _MODEL,
    ("skill novelty probe", "--provider"): _MODEL,
    ("skill routing", "--provider"): _MODEL,
    ("skill shorten", "--extract-model"): _MODEL,
    ("skill shorten", "--provider"): _MODEL,
    ("subjects run", "--judge"): _MODEL,
    ("subjects run", "--judge-provider"): _MODEL,
    ("subjects run", "--out-md"): _OUTPUT,
    ("subjects run", "--provider"): _MODEL,
    ("subjects run", "--work-model"): _MODEL,
    ("tools preference", "--provider"): _MODEL,
}

def _actions(parser: argparse.ArgumentParser):
    # argparse exposes no public iterator over a parser's registered actions.
    return parser._actions


def _is_subparser(action: argparse.Action) -> bool:
    # argparse also keeps the action returned by add_subparsers() private.
    return isinstance(action, argparse._SubParsersAction)


def _parsers(parser: argparse.ArgumentParser):
    """Yield (path, parser) for the root and every subparser, once per parser object."""
    seen = set()

    def walk(node, path):
        if node in seen:
            return
        seen.add(node)
        yield path, node
        for action in _actions(node):
            if _is_subparser(action):
                for name, child in action.choices.items():
                    yield from walk(child, path + (name,))

    yield from walk(parser, ())


def _missing_help(parser: argparse.ArgumentParser) -> set[tuple[str, str]]:
    """Return the command and primary name of each visible action without help."""
    missing = set()
    for path, leaf in _parsers(parser):
        for action in _actions(leaf):
            if action.help or _is_subparser(action):
                continue
            option = action.option_strings[0] if action.option_strings else action.dest
            missing.add((" ".join(path) or "dokimi", option))
    return missing


def _listed(rows: set[tuple[str, str]]) -> str:
    return "\n  ".join(f"{command}: {option}" for command, option in sorted(rows))


def test_every_option_has_help_or_is_deferred():
    missing = _missing_help(cli.build_parser()).difference(DEFERRED)
    assert not missing, (
        "options without help (add help=, or defer the command and option with a reason):\n  "
        + _listed(missing)
    )


def test_deferred_rows_still_exist_and_still_lack_help():
    stale = DEFERRED.keys() - _missing_help(cli.build_parser())
    assert not stale, "DEFERRED rows that are gone or documented:\n  " + _listed(stale)


def test_help_deferral_applies_only_to_its_command(monkeypatch):
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers()
    commands.add_parser("new-command").add_argument("--root")
    monkeypatch.setattr(cli, "build_parser", lambda: parser)

    with pytest.raises(AssertionError, match="new-command: --root"):
        test_every_option_has_help_or_is_deferred()


def test_shared_subparser_is_visited_once_across_command_groups():
    root = argparse.ArgumentParser()
    groups = root.add_subparsers()
    first = groups.add_parser("first").add_subparsers()
    second = groups.add_parser("second").add_subparsers()
    child = first.add_parser("shared")
    second.choices["alias"] = child
    assert [path for path, parser in _parsers(root) if parser is child] == [("first", "shared")]
