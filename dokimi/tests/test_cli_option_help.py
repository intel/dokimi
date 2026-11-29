# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Every option and positional of the CLI tree has help text (#94, Q15).

The walk covers every parser of ``dokimi.cli.build_parser()``. An action with no help fails
unless its option string (or positional name) is in ``DEFERRED``: the options that the renames
of the same wave still touch, plus the model and judge family that #1197 owns. ``argparse.SUPPRESS``
tombstones are not checked; they stay suppressed. A ``DEFERRED`` row must still exist on the CLI
and still lack help on some leaf, so the list drops a row as soon as its help lands.
"""

from __future__ import annotations

import argparse

from dokimi import cli

# Option strings with no help that are deferred, with the reason. Remove a row once its help lands.
DEFERRED: dict[str, str] = {
    "--escalate-provider": "model/judge family, #1197",
    "--extract-model": "model/judge family, #1197",
    "--extract-provider": "model/judge family, #1197",
    "--fill-model": "model/judge family, #1197",
    "--fill-provider": "model/judge family, #1197",
    "--judge": "model/judge family, #1197",
    "--judge-provider": "model/judge family, #1197",
    "--model": "model/judge family, #1197",
    "--provider": "model/judge family, #1197",
    "--work-model": "model/judge family, #1197",
    "--out-md": "output family, renamed by the output sibling",
    "--view-format": "output family, renamed by the output sibling",
    "--root": "inputs family, renamed by the inputs sibling",
}

_SKIPPED_ACTIONS = (argparse._HelpAction, argparse._VersionAction, argparse._SubParsersAction)


def _parsers(parser: argparse.ArgumentParser, path: tuple[str, ...] = ()):
    """Yield (path, parser) for the root and every subparser, once per parser object."""
    yield path, parser
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            seen: set[int] = set()
            for name, child in action.choices.items():
                if id(child) in seen:
                    continue
                seen.add(id(child))
                yield from _parsers(child, path + (name,))


def _actions():
    """Yield (command, action) for every checked option and positional of the CLI."""
    for path, parser in _parsers(cli.build_parser()):
        for action in parser._actions:
            if isinstance(action, _SKIPPED_ACTIONS) or action.help == argparse.SUPPRESS:
                continue
            yield " ".join(path) or "dokimi", action


def _names(action: argparse.Action) -> list[str]:
    return list(action.option_strings) or [action.dest]


def test_every_option_has_help_or_is_deferred():
    missing = []
    for command, action in _actions():
        if action.help:
            continue
        names = _names(action)
        if any(name in DEFERRED for name in names):
            continue
        missing.append(f"{command}: {'/'.join(names)}")
    assert not missing, (
        "options without help (add help=, or add the option to DEFERRED with a reason):\n  "
        + "\n  ".join(sorted(missing))
    )


def test_deferred_rows_still_exist_and_still_lack_help():
    present: dict[str, list[bool]] = {name: [] for name in DEFERRED}
    for _command, action in _actions():
        for name in action.option_strings:
            if name in DEFERRED:
                present[name].append(bool(action.help))
    stale = [name for name, flags in present.items() if not flags or all(flags)]
    assert not stale, (
        "DEFERRED rows that are gone or fully documented; remove them from the list: "
        + ", ".join(sorted(stale))
    )
