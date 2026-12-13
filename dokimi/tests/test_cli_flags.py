# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The flag contract (issue #94 §2.4, stages F1a and F1c): strict mode over the CLI tree.

Every option string on a parser of ``dokimi.cli.build_parser()`` is a canonical spelling in
``dokimi/cli_flags.py``, or a banned synonym that is a ``FLAG_MOVES`` tombstone for its leaf or
has a reason row in ``tests/data/cli_flags_allowlist.txt``, or a local flag whose last word is not
a stem the registry owns (``STEM_OWNERS``; else it needs a reason row). Every allowlist row needs
a reason (the legacy reasonless rows of F1a are ``LEGACY_NO_REASON``, a set that only shrinks), and an
allowlist row that no parser uses, or that is now canonical, fails too. A canonical spelling must also
mean its registry row on every leaf (switch or value, metavar, choices, type): ``meaning_problems``
checks that. ``MEANING_EXCEPTIONS`` pins the observed value and reason for each (leaf, spelling, aspect). The snapshot
``docs/reference/cli-interface.json`` must equal the dump of ``scripts/cli_surface.py``
(the #88 dumper); ``make cli-snapshot`` regenerates it.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from dokimi import cli, cli_flags

PROJECT = Path(__file__).resolve().parents[1]
ALLOWLIST = PROJECT / "tests" / "data" / "cli_flags_allowlist.txt"
SNAPSHOT = PROJECT / "docs" / "reference" / "cli-interface.json"
_ALLOWLIST_REL = "dokimi/tests/data/cli_flags_allowlist.txt"
_REGISTRY_REL = "dokimi/dokimi/cli_flags.py"
# The snapshot is written by the pinned interpreter (`make dev`). The dumper hashes validator
# source with ast.dump, whose output differs between Python versions, so the content check runs
# on that interpreter only. CI runs it there in the `typecheck` job, on every PR; the other
# matrix legs keep the ratchet and the structural checks.
PINNED_PYTHON = (3, 13)

_spec = importlib.util.spec_from_file_location("cli_surface", PROJECT / "scripts" / "cli_surface.py")
assert _spec and _spec.loader
cs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cs)


@dataclass(frozen=True)
class Use:
    """One option string on one parser, with what the parser does with it.

    ``nargs`` is 0 for a switch, ``metavar`` is the explicit one (None when not set) and
    ``choices`` contains the parser's fixed set of values (None when unspecified).
    """

    leaf: str
    option: str
    action: str
    type: str
    dest: str
    nargs: object = None
    metavar: str | None = None
    choices: frozenset[str] | None = None


def _type_name(type_: object) -> str:
    if type_ is None:
        return "str"
    return getattr(type_, "__name__", type(type_).__name__)


def _metavar_text(metavar: object) -> str | None:
    if isinstance(metavar, tuple):
        return " ".join(str(part) for part in metavar)
    return metavar if isinstance(metavar, str) else None


def uses(parser: argparse.ArgumentParser) -> list[Use]:
    """Every option string of ``parser`` and of its subcommands, root first, in parser order.

    ``-h/--help`` and ``--version`` are left out: argparse adds them to every parser.
    """
    found: list[Use] = []

    def walk(node: argparse.ArgumentParser, path: str) -> None:
        for action in node._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, sub in sorted(action.choices.items()):
                    walk(sub, f"{path} {name}")
            elif not isinstance(action, (argparse._HelpAction, argparse._VersionAction)):
                metavar = _metavar_text(action.metavar)
                choices = None if action.choices is None else frozenset(map(str, action.choices))
                for option in action.option_strings:
                    found.append(Use(path, option, type(action).__name__,
                                     _type_name(action.type), action.dest,
                                     action.nargs, metavar, choices))

    walk(parser, "dokimi")
    return found


def load_allowlist(path: Path = ALLOWLIST) -> dict[str, str]:
    """Allowlisted spelling -> reason ("" for a row that has none). ``#`` starts a comment."""
    rows: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        spelling, _, reason = raw.partition("#")
        spelling = spelling.strip()
        if spelling:
            rows[spelling] = reason.strip()
    return rows


# Words the registry owns as a flag's last word (issue #94 §2.4, "no local flag may reuse a stem").
STEM_OWNERS = frozenset({"out", "model", "judge", "usd", "budget", "token", "reps", "json", "format", "strict"})
KEBAB = re.compile(r"-[a-z0-9]|--[a-z0-9]+(-[a-z0-9]+)*")

# Spellings allowlisted without a reason before F1c: the legacy rows, which F1b removes. A row
# that gets a reason, or is deleted, leaves this set in the same change (test_no_row_without_a_reason_is_new).
LEGACY_NO_REASON: frozenset[str] = frozenset({
    "--all", "--all-atoms", "--allow-unsafe", "--allow-unsupported", "--artifact",
    "--baseline-harness", "--bases", "--both", "--calls", "--candidate", "--catalog",
    "--checklist", "--command-template", "--competitors", "--context", "--count",
    "--debug-retrieval", "--description", "--docker", "--domain", "--embeddings",
    "--escalate-provider", "--escalate-ties", "--eval", "--factors", "--fail-fast", "--file",
    "--fill-gaps", "--fill-provider", "--golden-runs", "--grader", "--grounded",
    "--grounded-from-topics", "--groups", "--image", "--include-resources", "--input", "--intents",
    "--judge-temperature", "--keep", "--kind", "--large-bytes", "--lexical-only", "--limit",
    "--manifest-file", "--max-atoms", "--max-bases", "--max-file-words", "--max-iterations",
    "--max-resource-words", "--max-turns", "--metric", "--min-accuracy", "--mode", "--no-classify",
    "--no-confirm-carriers", "--no-paraphrase", "--no-plugin-deltas", "--no-recursive",
    "--no-reversal", "--no-shorten", "--no-stored", "--no-validate", "--no-verify", "--novelty",
    "--only", "--pairwise", "--personas", "--personas-count", "--placebo-text", "--plugins",
    "--pool-replicates", "--probes", "--queries", "--queries-from-headings",
    "--questions-per-topic", "--ragas", "--ragas-provider", "--rebuild-image", "--redraws",
    "--regular-runs", "--repo", "--require-validated", "--resource-roles", "--reviewers",
    "--rewrite", "--roles", "--salt", "--save-analysis", "--scenarios", "--scorer", "--sequential",
    "--session-turns", "--sim-threshold", "--skip-work", "--source-dir", "--spec", "--static",
    "--swe-bench", "--tasks-subdir", "--threshold", "--tier", "--tools", "--top-n", "--topics",
    "--treatment-arm", "--trigger-set", "--turn-reminder", "--typed-max-len", "--validate",
    "--validity", "--variants", "--warm", "--window", "--wordings", "--work-baseline-harness",
    "--work-command-template", "--work-output-dir",
})


def stem(option: str) -> str:
    """The word a flag is named for: its last word, without the ``--`` and ``no-`` prefixes."""
    return option.removeprefix("--").removeprefix("no-").rsplit("-", 1)[-1]


def _moved(leaf: str, option: str, moves: Iterable[cli_flags.FlagMove]) -> bool:
    """True when a FlagMove tombstones ``option`` on ``leaf`` (the leaf's argv path has no ``dokimi``)."""
    path = tuple(leaf.split()[1:])
    return any(move.old == option and (not move.leaves or path in move.leaves) for move in moves)


def _use_problem(use: Use, banned: Mapping[str, cli_flags.Concept],
                 moves: Sequence[cli_flags.FlagMove]) -> str | None:
    """The strict-contract break of one spelling that is neither canonical nor allowlisted with a reason."""
    concept = banned.get(use.option)
    if concept is not None:
        if _moved(use.leaf, use.option, moves):
            return None
        if concept.canonical:
            spellings = ", ".join(f"`{f.spelling}`" for f in concept.canonical)
            return (f"{use.leaf}: `{use.option}` is a banned synonym of `{concept.name}`. Use "
                    f"{spellings} ({_REGISTRY_REL}), or tombstone it in FLAG_MOVES. If the old spelling "
                    f"must stay, add `{use.option}  # <reason>` to {_ALLOWLIST_REL}.")
        return (f"{use.leaf}: `{use.option}` is a banned synonym of `{concept.name}`, which has no "
                f"canonical spelling yet. Keep it with `{use.option}  # <reason>` in {_ALLOWLIST_REL}.")
    if not KEBAB.fullmatch(use.option):
        return (f"{use.leaf}: `{use.option}` is not lower kebab-case (`--word-word`). Rename it, or "
                f"with a reason add `{use.option}  # <reason>` to {_ALLOWLIST_REL}.")
    if stem(use.option) in STEM_OWNERS:
        return (f"{use.leaf}: `{use.option}` is a local flag that ends in `{stem(use.option)}`, a stem the "
                f"registry owns ({_REGISTRY_REL}). Rename it, or with a reason add "
                f"`{use.option}  # <reason>` to {_ALLOWLIST_REL}.")
    return None


def _row_problem(spelling: str, reason: str, used: set[str], canonical: Mapping[str, object]) -> str | None:
    """The break of one allowlist row: unused, canonical now, or without a reason (unless legacy)."""
    if spelling not in used:
        return f"{_ALLOWLIST_REL}: `{spelling}` is used by no parser any more; delete the row."
    if spelling in canonical:
        return f"{_ALLOWLIST_REL}: `{spelling}` is a canonical spelling now; delete the row."
    if not reason and spelling not in LEGACY_NO_REASON:
        return (f"{_ALLOWLIST_REL}: `{spelling}` has no reason; add `# <why>` after it, or "
                "delete the row if no rule needs it.")
    return None


def violations(found: Sequence[Use], allowlist: Mapping[str, str],
               concepts: Iterable[cli_flags.Concept] = cli_flags.CONCEPTS,
               moves: Iterable[cli_flags.FlagMove] = cli_flags.FLAG_MOVES) -> list[str]:
    """Every break of the strict flag contract (F1c), as a message that says how to fix it.

    A canonical spelling passes. A banned synonym passes only as a FlagMove tombstone for its leaf or
    with a reason row. A local flag passes unless it is not lower kebab-case or its last word is a stem
    the registry owns, and then it needs a reason row. Every allowlist row needs a reason, and must still be used and non-canonical.
    Empty when clean.
    """
    concepts = tuple(concepts)
    moves = tuple(moves)
    canonical = {f.spelling: c for c in concepts for f in c.canonical}
    banned = {s: c for c in concepts for s in c.banned}
    problems: list[str] = []
    seen: set[tuple[str, str]] = set()
    for use in found:
        if (use.leaf, use.option) in seen:
            continue
        seen.add((use.leaf, use.option))
        if use.option in canonical or allowlist.get(use.option, ""):
            continue
        problem = _use_problem(use, banned, moves)
        if problem is not None:
            problems.append(problem)
    used = {use.option for use in found}
    for spelling, reason in sorted(allowlist.items()):
        problem = _row_problem(spelling, reason, used, canonical)
        if problem is not None:
            problems.append(problem)
    return problems


def _tree_violations() -> list[str]:
    return violations(uses(cli.build_parser()), load_allowlist())


# Types a parser may use for each registry kind. A kind not listed takes any type.
_TYPES_BY_KIND: Mapping[str, frozenset[str]] = {
    "int": frozenset({"int", "non_negative_int", "phase_seconds", "positive_int"}),
    "float": frozenset({"docker_cpus", "float", "positive_fraction", "unit_interval"}),
    "usd": frozenset({"positive_usd", "_usd"}),
}

# An exception covers one observed value on one leaf. Its reason explains the difference from the registry.
ExceptionValue = str | bool | frozenset[str] | None
MEANING_EXCEPTIONS: dict[tuple[str, str, str], tuple[ExceptionValue, str]] = {
    ("dokimi scorecard build", "--profile", "choices"): (None, "Release cards accept the owner's delivery profile name."),
    ("dokimi catalog trigger-probe", "--timeout", "type"): ("float",
        "The probe accepts fractional seconds per run."),
    ("dokimi catalog routing-compare", "--arm", "choices"): (frozenset({"lexical", "model"}),
        "Selects a built-in comparison arm by name. The registry accepts [NAME=]REF."),
    ("dokimi eval triggers generate", "--fail-on", "choices"): (frozenset({"warn"}),
        "Only warnings can trigger this gate."),
    ("dokimi repo budget", "--fail-on", "choices"): (frozenset({"warn"}),
        "Only warnings can trigger this gate."),
    ("dokimi arms plugin-delta", "--baseline", "metavar"): ("baseline:NAME|FILE",
        "The plugin delta reads a baseline arms.v1 file or a named baseline's; it does not accept a run."),
    ("dokimi docs compare", "--baseline", "metavar"): ("baseline:NAME|FILE",
        "The compare reads a baseline snapshot file or a named baseline's; it does not accept a run."),
    ("dokimi repo scan", "--baseline", "metavar"): ("baseline:NAME|FILE",
        "The readiness gate reads a baseline file or a named baseline's; it does not accept a run."),
    ("dokimi repo scan", "--fail-on", "choices"): (frozenset({"fail"}),
        "Only a failure can trigger this gate."),
    ("dokimi repo reach", "--max-usd-per-cell", "type"): ("float",
        "The existing probe parses a float and checks its budget in the handler."),
    ("dokimi repo skill-reach", "--max-usd-per-cell", "type"): ("float",
        "The existing probe parses a float and checks its budget in the handler."),
    ("dokimi arms run", "--judge", "switch"): (True,
        "a switch that adds the LLM-as-judge; the registry's role_models `--judge` takes "
        "PROVIDER/MODEL. The clash issue #94 names (sec. 2.4, D10); F1b moves this leaf to `--judge P/M`"),
    ("dokimi arms matrix-run", "--judge", "switch"): (True,
        "a switch that adds the LLM-as-judge; the registry's role_models `--judge` takes "
        "PROVIDER/MODEL. The clash issue #94 names (sec. 2.4, D10); F1b moves this leaf to `--judge P/M`"),
    ("dokimi subjects run", "--judge", "switch"): (True,
        "a switch that adds the LLM-as-judge; the registry's role_models `--judge` takes "
        "PROVIDER/MODEL. The clash issue #94 names (sec. 2.4, D10); F1b moves this leaf to `--judge P/M`"),
    ("dokimi eval tasks generate", "--from", "choices"): (frozenset({"graph", "history", "prs", "replay"}),
        "selects a task source kind; the registry's `--from RUN` is the inputs concept. Decide the row at F1b"),
    ("dokimi repo reach", "--from", "metavar"): ("REACH_JSON",
        "takes a REACH_JSON file, not a RUN; the registry's `--from RUN` is the inputs concept. "
        "Not one of the #94 audit rows: rename it or split the concept at F1b"),
    ("dokimi eval import", "--format", "choices"): (None,
        "forces an input format (no choices); the registry's `--format` is a render format "
        "(output concept). Not one of the #94 audit rows; split at F1b"),
    ("dokimi trace consistency", "--arm", "metavar"): ("LABEL=GLOB",
        "LABEL=GLOB selects traces by glob, not the `[NAME=]REF` of the arm concept. Not one of "
        "the #94 audit rows; rename at F1b"),
    ("dokimi arms run", "--arm", "metavar"): ("SPEC",
        "an arms run arm is an arm spec (baseline, docs:SOURCE, skill:PATH, ...) with no NAME= part; "
        "the old --arms took the same list"),
    ("dokimi arms matrix-run", "--arm", "metavar"): ("SPEC",
        "an arms run arm is an arm spec (baseline, docs:SOURCE, skill:PATH, ...) with no NAME= part; "
        "the old --arms took the same list"),
    ("dokimi explore run", "--arm", "metavar"): ("ARM",
        "an explore arm is oracle, empty or command:<template>, not the [NAME=]REF of arms run; "
        "the old --arms took the same list"),
    ("dokimi eval triggers generate", "--questions", "metavar"): ("PATH=LABEL",
        "repeatable PATH=LABEL pairs; the registry's `--questions FILE` is one file. F1b aligns it"),
}


def _registered_choices(value: str) -> frozenset[str]:
    """Read a brace-delimited list or pipe-separated alternatives. Other values only require choices to exist."""
    if value.startswith("{") and value.endswith("}"):
        return frozenset(part.strip() for part in value[1:-1].split(","))
    if "|" in value:
        return frozenset(part.strip() for part in value.split("|"))
    return frozenset()


def _choice_clash(flag: cli_flags.Flag, choices: frozenset[str] | None) -> tuple[str, str] | None:
    if choices == frozenset():
        return "empty_choices", "has an empty set of allowed choices"
    if (flag.kind == "choice") != (choices is not None):
        shape = "has no choices" if choices is None else "has choices"
        return "choices", f"{shape}, but the registry kind is `{flag.kind}`"
    if choices is not None:
        expected = _registered_choices(flag.value)
        if expected and choices != expected:
            return "choices", f"has choices {sorted(choices)}, the registry lists {sorted(expected)}"
    return None


def meaning_clashes(found: Sequence[Use],
                    concepts: Iterable[cli_flags.Concept] = cli_flags.CONCEPTS,
                    ) -> list[tuple[Use, str, str]]:
    """(use, aspect, what clashes) for every use of a canonical spelling that disagrees
    with its registry row. Aspects: ``switch`` (a switch where the kind takes a value, or the
    reverse), ``metavar`` (set, and differs from ``value``), ``choices`` (choices where the kind is
    not ``choice``, or a missing or divergent set for a ``choice`` row), ``empty_choices``
    (an explicit empty set of choices), and ``type``
    (outside ``_TYPES_BY_KIND``). A flag's
    repeatability is not compared.
    """
    flags = {flag.spelling: flag for concept in concepts for flag in concept.canonical}
    clashes: list[tuple[Use, str, str]] = []
    for use in found:
        flag = flags.get(use.option)
        if flag is None:
            continue
        if (flag.kind == "flag") != (use.nargs == 0):
            shape = "a switch" if use.nargs == 0 else "a value"
            clashes.append((use, "switch", f"is {shape} here, but the registry kind is `{flag.kind}`"))
        metavar = use.metavar
        if metavar is not None and use.nargs == "+" and flag.value.endswith(" ...]"):
            metavar = f"{metavar} [{metavar} ...]"
        if flag.kind != "flag" and metavar is not None and metavar != flag.value:
            clashes.append((use, "metavar", f"has metavar `{metavar}`, the registry says `{flag.value}`"))
        if choice_clash := _choice_clash(flag, use.choices):
            clashes.append((use, *choice_clash))
        allowed = _TYPES_BY_KIND.get(flag.kind)
        if allowed is not None and use.type not in allowed:
            clashes.append((use, "type", f"has type `{use.type}`, kind `{flag.kind}` takes "
                                            f"{' or '.join(sorted(allowed))}"))
    return clashes


def meaning_problems(found: Sequence[Use],
                     exceptions: Mapping[tuple[str, str, str], tuple[ExceptionValue, str]] = MEANING_EXCEPTIONS,
                     concepts: Iterable[cli_flags.Concept] = cli_flags.CONCEPTS) -> list[str]:
    """Each mismatch outside the recorded exceptions, plus any stale or unexplained exception."""
    problems = []
    clashing = set()
    for use, aspect, what in meaning_clashes(found, concepts):
        key = (use.leaf, use.option, aspect)
        clashing.add(key)
        if key not in exceptions:
            problems.append(f"{use.leaf}: `{use.option}` {what}. Use the registry meaning, or add the row to "
                            "MEANING_EXCEPTIONS in dokimi/tests/test_cli_flags.py with a reason.")
            continue
        expected, _ = exceptions[key]
        values = {"switch": use.nargs == 0, "choices": use.choices, "empty_choices": use.choices,
                  "type": use.type, "metavar": use.metavar}
        observed = values[aspect]
        if observed != expected:
            problems.append(f"{use.leaf}: `{use.option}` ({aspect}) {what}. "
                            f"The existing exception covers {expected!r}.")
    problems += [f"MEANING_EXCEPTIONS: `{option}` on `{leaf}` ({aspect}) no longer clashes; delete the row."
                 for leaf, option, aspect in sorted(set(exceptions) - clashing)]
    problems += [f"MEANING_EXCEPTIONS: `{option}` on `{leaf}` ({aspect}) has no reason; say why it stays."
                 for (leaf, option, aspect), (_, reason) in exceptions.items() if not reason.strip()]
    return problems


def _tree_meaning_problems() -> list[str]:
    return meaning_problems(uses(cli.build_parser()))


def _subparser(parser: argparse.ArgumentParser, *path: str) -> argparse.ArgumentParser:
    node = parser
    for name in path:
        (sub,) = [a for a in node._actions if isinstance(a, argparse._SubParsersAction)]
        node = sub.choices[name]
    return node


def test_registry_data_is_consistent():
    assert cli_flags.registry_problems() == []


def _concept(name: str, canonical: Sequence[str] = (), banned: Sequence[str] = ()) -> cli_flags.Concept:
    return cli_flags.Concept(name=name, help=name,
                             canonical=tuple(cli_flags.Flag(s) for s in canonical),
                             banned=tuple(banned))


@pytest.mark.parametrize(("concepts", "message"), [
    ([_concept("a", canonical=["out"])], "a: canonical `out` is not an option"),
    ([_concept("a", canonical=["--out"]), _concept("b", canonical=["--out"])],
     "`--out` is canonical in both a and b"),
    ([_concept("a", banned=["-o"])], "a: banned `-o` is not a long option"),
    ([_concept("a", canonical=["--out"]), _concept("b", banned=["--out"])],
     "`--out` is canonical in a and banned in b"),
    ([_concept("a", banned=["--old"]), _concept("b", banned=["--old"])],
     "`--old` is banned in both a and b"),
])
def test_registry_problems_flags_each_inconsistency(concepts, message):
    assert message in cli_flags.registry_problems(concepts)


def test_every_spelling_on_the_tree_passes_the_strict_contract():
    problems = _tree_violations()
    assert problems == [], "\n".join(problems)


def test_every_registered_flag_has_one_meaning_on_the_tree():
    problems = _tree_meaning_problems()
    assert problems == [], "\n".join(problems)


def test_meaning_clashes_name_each_disagreement_with_its_registry_row():
    concepts = (cli_flags.Concept(name="x", help="", canonical=(
        cli_flags.Flag("--n", "N", "int"),
        cli_flags.Flag("--sw", kind="flag"),
        cli_flags.Flag("--pick", "A|B", "choice"),
        cli_flags.Flag("--name", "NAME", "text"),
    )),)
    found = [
        Use("dokimi a", "--n", "_StoreAction", "str", "n", None, "SEED"),
        Use("dokimi a", "--sw", "_StoreAction", "str", "sw", None, None),
        Use("dokimi a", "--pick", "_StoreAction", "str", "pick", None, None),
        Use("dokimi a", "--name", "_StoreAction", "str", "name", None, "NAME", frozenset({"name"})),
        Use("dokimi a", "--name", "_StoreAction", "str", "name", None, "NAME"),
    ]
    text = [what for _use, _aspect, what in meaning_clashes(found, concepts)]
    assert text == [
        "has metavar `SEED`, the registry says `N`",
        "has type `str`, kind `int` takes int or non_negative_int or phase_seconds or positive_int",
        "is a value here, but the registry kind is `flag`",
        "has no choices, but the registry kind is `choice`",
        "has choices, but the registry kind is `text`",
    ]
    # The other direction: a switch where the kind takes a value.
    switch = [Use("dokimi a", "--n", "_StoreTrueAction", "int", "n", 0, None)]
    assert [what for *_, what in meaning_clashes(switch, concepts)] == [
        "is a switch here, but the registry kind is `int`"]


@pytest.mark.parametrize(("value", "choices", "clashes"), [
    ("native|none", ["none", "native"], False),
    ("native | none", ["none", "native"], False),
    ("native|none", ["native", "none", "auto"], True),
    ("{warn,fail}", ["warn"], True),
    ("{warn, fail}", ["warn", "fail"], False),
    ("FORMAT", ["json", "text"], False),
])
def test_enumerated_choice_values_match_the_registry(value, choices, clashes):
    concepts = (cli_flags.Concept(name="x", help="", canonical=(cli_flags.Flag("--pick", value, "choice"),)),)
    parser = argparse.ArgumentParser()
    parser.add_argument("--pick", choices=choices)
    assert [aspect for _, aspect, _ in meaning_clashes(uses(parser), concepts)] == (
        ["choices"] if clashes else [])


@pytest.mark.parametrize(("kind", "value"), [("choice", "FORMAT"), ("text", "NAME")])
def test_empty_choices_are_reported_for_any_kind(kind, value):
    concepts = (cli_flags.Concept(name="x", help="", canonical=(cli_flags.Flag("--pick", value, kind),)),)
    parser = argparse.ArgumentParser()
    parser.add_argument("--pick", choices=[])
    assert [aspect for _, aspect, _ in meaning_clashes(uses(parser), concepts)] == ["empty_choices"]


def test_format_exception_does_not_allow_empty_choices():
    parser = cli.build_parser()
    node = _subparser(parser, "eval", "import")
    action = next(action for action in node._actions if "--format" in action.option_strings)
    action.choices = []
    problems = meaning_problems(uses(parser))
    assert any("`--format` has an empty set of allowed choices" in problem for problem in problems)


def test_a_usd_flag_requires_a_current_cli_usd_type():
    concepts = (cli_flags.Concept(name="x", help="", canonical=(cli_flags.Flag("--max-usd", "USD", "usd"),)),)
    found = [Use("dokimi a", "--max-usd", "_StoreAction", t, "max_usd", None, None)
             for t in ("positive_usd", "_usd", "float", "usd_amount")]
    assert [what for *_, what in meaning_clashes(found, concepts)] == [
        "has type `float`, kind `usd` takes _usd or positive_usd",
        "has type `usd_amount`, kind `usd` takes _usd or positive_usd",
    ]


@pytest.mark.parametrize(("kind", "converter"), [
    ("int", "non_negative_int"), ("float", "unit_interval"), ("float", "positive_fraction"), ("float", "docker_cpus"),
])
def test_constrained_numeric_converters_match_their_registry_kind(kind, converter):
    concepts = (cli_flags.Concept(name="x", help="", canonical=(cli_flags.Flag("--n", "N", kind),)),)
    found = [Use("dokimi a", "--n", "_StoreAction", converter, "n", None, "N")]
    assert meaning_clashes(found, concepts) == []


def test_a_float_flag_takes_float_and_not_an_int():
    concepts = (cli_flags.Concept(name="x", help="", canonical=(cli_flags.Flag("--rate", "RATE", "float"),)),)
    found = [Use("dokimi a", "--rate", "_StoreAction", t, "rate", None, "RATE") for t in ("float", "int")]
    assert [what for *_, what in meaning_clashes(found, concepts)] == [
        "has type `int`, kind `float` takes docker_cpus or float or positive_fraction or unit_interval"]


def test_a_new_use_that_clashes_fails_and_an_exception_is_leaf_scoped(monkeypatch):
    real = cli.build_parser

    def with_judge_switch() -> argparse.ArgumentParser:
        parser = real()
        _subparser(parser, "docs", "check").add_argument("--judge", action="store_true")
        return parser

    monkeypatch.setattr(cli, "build_parser", with_judge_switch)
    problems = _tree_meaning_problems()
    assert problems == [
        "dokimi docs check: `--judge` is a switch here, but the registry kind is `model_ref`. Use the "
        "registry meaning, or add the row to MEANING_EXCEPTIONS in dokimi/tests/test_cli_flags.py with a reason."
    ], problems


def test_a_meaning_exception_that_no_longer_clashes_fails():
    found = [Use("dokimi arms run", "--judge", "_StoreAction", "_judge_ref", "judge", None, "PROVIDER/MODEL")]
    problems = meaning_problems(found, {("dokimi arms run", "--judge", "switch"): (True, "reason")})
    assert problems == ["MEANING_EXCEPTIONS: `--judge` on `dokimi arms run` (switch) no longer clashes; "
                        "delete the row."]


def test_the_walk_covers_the_whole_tree():
    found = uses(cli.build_parser())
    leaves = {use.leaf for use in found}
    assert {"dokimi docs check", "dokimi repo scan"} <= leaves
    assert len({use.option for use in found}) > 200
    assert all(use.dest for use in found)


def test_a_new_local_flag_on_an_owned_stem_fails_the_stem_rule(monkeypatch):
    real = cli.build_parser

    def with_new_flag() -> argparse.ArgumentParser:
        parser = real()
        _subparser(parser, "docs", "check").add_argument("--sample-out", default=None)
        return parser

    monkeypatch.setattr(cli, "build_parser", with_new_flag)
    problems = _tree_violations()
    assert any(p.startswith("dokimi docs check: `--sample-out` is a local flag that ends in `out`")
               and f"add `--sample-out  # <reason>` to {_ALLOWLIST_REL}" in p for p in problems), problems


def test_a_new_local_flag_on_a_free_stem_passes_without_a_row(monkeypatch):
    real = cli.build_parser

    def with_new_flag() -> argparse.ArgumentParser:
        parser = real()
        _subparser(parser, "docs", "check").add_argument("--sample-size", type=int, default=1)
        return parser

    monkeypatch.setattr(cli, "build_parser", with_new_flag)
    assert not [p for p in _tree_violations() if "`--sample-size`" in p]


@pytest.mark.parametrize("option", ["--judge_model", "--sample_out", "--Sample-Out", "--sampleOut"])
def test_a_new_local_flag_that_is_not_kebab_case_fails(monkeypatch, option):
    real = cli.build_parser

    def with_new_flag() -> argparse.ArgumentParser:
        parser = real()
        _subparser(parser, "docs", "check").add_argument(option, default=None)
        return parser

    monkeypatch.setattr(cli, "build_parser", with_new_flag)
    problems = _tree_violations()
    assert [p for p in problems if f"`{option}` is not lower kebab-case" in p], problems
    found = [Use("dokimi run", option, "_StoreAction", "str", "x")]
    assert violations(found, {option: "the external runner passes it"}, (), ()) == []


def test_a_banned_spelling_with_a_flag_move_for_its_leaf_passes():
    fixture = (cli_flags.Concept(name="output", help="", canonical=(cli_flags.Flag("--out"),),
                                 banned=("--outfile",)),)
    moves = (cli_flags.FlagMove("--outfile", "--out", leaves=(("run",),)),)
    found = [Use("dokimi run", "--outfile", "_StoreAction", "str", "outfile")]
    assert violations(found, {}, fixture, moves) == []
    other_leaf = [Use("dokimi arms run", "--outfile", "_StoreAction", "str", "outfile")]
    assert len(violations(other_leaf, {}, fixture, moves)) == 1


def test_a_banned_spelling_with_a_reason_passes_and_without_one_fails():
    fixture = (cli_flags.Concept(name="output", help="", canonical=(cli_flags.Flag("--out"),),
                                 banned=("--outfile",)),)
    found = [Use("dokimi run", "--outfile", "_StoreAction", "str", "outfile")]
    assert violations(found, {"--outfile": "the external runner passes it"}, fixture, ()) == []
    assert len(violations(found, {"--outfile": ""}, fixture, ())) == 2  # the banned use and the reasonless row


def test_a_local_flag_on_an_owned_stem_passes_with_a_reason():
    found = [Use("dokimi run", "--sample-out", "_StoreAction", "str", "sample_out")]
    assert violations(found, {"--sample-out": "the external runner passes it"}, (), ()) == []
    assert len(violations(found, {}, (), ())) == 1


def test_a_row_without_a_reason_fails_even_when_its_flag_is_clean():
    found = [Use("dokimi run", "--sample-size", "_StoreAction", "int", "sample_size")]
    problems = violations(found, {"--sample-size": ""}, (), ())
    assert problems == [f"{_ALLOWLIST_REL}: `--sample-size` has no reason; add `# <why>` after it, "
                        "or delete the row if no rule needs it."], problems


def test_no_row_without_a_reason_is_new():
    # The reasonless rows are the legacy spellings of issue #94 F1a. A new row needs a reason; a
    # legacy row that gets one (or is deleted) must leave LEGACY_NO_REASON in the same change.
    reasonless = {spelling for spelling, reason in load_allowlist().items() if not reason}
    assert reasonless == LEGACY_NO_REASON, (
        f"new reasonless rows: {sorted(reasonless - LEGACY_NO_REASON)}; "
        f"legacy rows gone or with a reason: {sorted(LEGACY_NO_REASON - reasonless)}")


def test_a_new_banned_synonym_fails_and_names_the_registry_spelling(monkeypatch):
    real = cli.build_parser

    def with_banned_flag() -> argparse.ArgumentParser:
        parser = real()
        _subparser(parser, "docs", "check").add_argument("--trials", type=int, default=1)
        return parser

    monkeypatch.setattr(cli, "build_parser", with_banned_flag)
    problems = violations(uses(cli.build_parser()), load_allowlist())
    # Anchored on the injected leaf.
    assert any(
        p.startswith("dokimi docs check: ") and "`--trials` is a banned synonym of `reps`" in p and "`--reps`" in p
        for p in problems
    ), problems


def test_an_allowlisted_banned_spelling_still_passes_on_a_new_leaf(monkeypatch):
    # Only the new leaf is under test: the tree's violations must not change.
    assert any("--root" in c.banned for c in cli_flags.CONCEPTS)  # the spelling below must be banned and allowlisted
    real = cli.build_parser
    before = violations(uses(real()), load_allowlist())

    def on_another_leaf() -> argparse.ArgumentParser:
        parser = real()
        _subparser(parser, "repo", "scan").add_argument("--root", default=None)
        return parser

    monkeypatch.setattr(cli, "build_parser", on_another_leaf)
    assert _tree_violations() == before


def test_a_banned_synonym_is_named_with_its_canonical_spelling():
    fixture = (cli_flags.Concept(name="output", help="", canonical=(cli_flags.Flag("--out"),),
                                 banned=("--outfile",)),)
    found = [Use("dokimi run", "--outfile", "_StoreAction", "str", "outfile")]
    (problem,) = violations(found, {}, fixture)
    assert "banned synonym of `output`" in problem and "`--out`" in problem


def test_a_banned_spelling_of_an_undecided_concept_needs_a_reason_not_a_canonical_name():
    fixture = (cli_flags.Concept(name="max_tokens", help="", canonical=(), banned=("--max-tokens",)),)
    found = [Use("dokimi run", "--max-tokens", "_StoreAction", "int", "max_tokens")]
    (problem,) = violations(found, {}, fixture, ())
    assert "banned synonym of `max_tokens`, which has no canonical spelling yet" in problem
    assert "`--max-tokens  # <reason>`" in problem


def test_allowlist_rows_that_are_unused_or_canonical_fail():
    fixture = (cli_flags.Concept(name="output", help="", canonical=(cli_flags.Flag("--out"),)),)
    found = [Use("dokimi run", "--out", "_StoreAction", "str", "out")]
    problems = violations(found, {"--gone": "", "--out": ""}, fixture)
    assert any("`--gone` is used by no parser" in p for p in problems)
    assert any("`--out` is a canonical spelling now" in p for p in problems)
    assert len(problems) == 2


@pytest.mark.skipif(sys.version_info[:2] != PINNED_PYTHON,
                    reason="the content check runs on the pinned Python, in CI's typecheck job")
def test_the_cli_interface_snapshot_is_current():
    stored = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert cs.dump_surface() == stored, (
        f"{SNAPSHOT.relative_to(PROJECT.parent)} is stale: run `make cli-snapshot` in dokimi/ "
        "and commit the result")


def test_the_snapshot_check_notices_a_new_flag(monkeypatch):
    # Both dumps come from this interpreter, so the check holds on every Python version.
    before = cs.dump_surface()
    real = cli.build_parser

    def with_new_flag() -> argparse.ArgumentParser:
        parser = real()
        _subparser(parser, "docs", "check").add_argument("--sample-size", type=int, default=1)
        return parser

    monkeypatch.setattr(cli, "build_parser", with_new_flag)
    assert cs.dump_surface() != before


def test_an_exception_covers_its_aspect_only_on_its_pair():
    # The excepted switch clash on `--judge` stays excepted; a value use of the same spelling on
    # the same leaf is a different clash (metavar), and it is reported.
    found = [
        Use("dokimi arms run", "--judge", "_StoreTrueAction", "bool", "judge", 0, None),
        Use("dokimi arms run", "--judge", "_StoreAction", "int", "judge", None, "N"),
    ]
    exceptions = {("dokimi arms run", "--judge", "switch"): (True, "reason")}
    problems = meaning_problems(found, exceptions)
    assert problems == [
        "dokimi arms run: `--judge` has metavar `N`, the registry says `PROVIDER/MODEL`. Use the "
        "registry meaning, or add the row to MEANING_EXCEPTIONS in dokimi/tests/test_cli_flags.py with a reason."
    ], problems


def test_a_meaning_exception_needs_a_reason():
    found = [Use("dokimi arms run", "--judge", "_StoreTrueAction", "bool", "judge", 0, None)]
    problems = meaning_problems(found, {("dokimi arms run", "--judge", "switch"): (True, " ")})
    assert problems == ["MEANING_EXCEPTIONS: `--judge` on `dokimi arms run` (switch) has no reason; "
                        "say why it stays."]


def test_a_tuple_metavar_is_compared_as_one_text():
    assert _metavar_text(("A", "B")) == "A B"
    assert _metavar_text("N") == "N"
    assert _metavar_text(None) is None


@pytest.mark.parametrize(("path", "option", "aspect", "changed"), [
    (("catalog", "trigger-probe"), "--timeout", "type", str),
    (("repo", "budget"), "--fail-on", "choices", ("warn", "bogus")),
    (("eval", "tasks", "generate"), "--from", "choices", ("graph", "prs")),
    (("repo", "reach"), "--from", "metavar", "OTHER_FILE"),
    (("repo", "reach"), "--max-usd-per-cell", "type", str),
])
def test_meaning_exception_only_covers_its_recorded_value(path, option, aspect, changed):
    parser = cli.build_parser()
    action = next(a for a in _subparser(parser, *path)._actions if option in a.option_strings)
    setattr(action, aspect, changed)
    problems = meaning_problems(uses(parser))
    assert len(problems) == 1
    assert option in problems[0] and aspect in problems[0] and " ".join(path) in problems[0]
    assert "The existing exception covers" in problems[0]


def test_exception_can_check_the_observed_empty_set_of_choices():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pick", choices=[])
    concept = cli_flags.Concept(name="x", help="", canonical=(cli_flags.Flag("--pick", "A|B", "choice"),))
    rows: dict[tuple[str, str, str], tuple[ExceptionValue, str]] = {
        ("dokimi", "--pick", "empty_choices"): (frozenset(), "Intentionally disabled.")}
    assert meaning_problems(uses(parser), rows, (concept,)) == []


@pytest.mark.parametrize(("nargs", "metavar", "clashes"), [
    ("+", "F", False), (None, "F", True), ("+", "N", True),
])
def test_a_repeated_registry_metavar_matches_argparse_usage(nargs, metavar, clashes):
    parser = argparse.ArgumentParser()
    parser.add_argument("--budget", metavar=metavar, nargs=nargs, type=float)
    concept = cli_flags.Concept(name="tokens", help="", canonical=(cli_flags.Flag("--budget", "F [F ...]", "float"),))
    assert bool(meaning_clashes(uses(parser), (concept,))) == clashes
