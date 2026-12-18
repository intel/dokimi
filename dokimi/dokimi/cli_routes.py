# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The CLI route table: where each root and leaf is listed in ``dokimi --help``, whether it
can spend money, and which old paths are tombstones.

``dokimi.cli`` reads the table to build the sectioned help and the ``[free]``/``[paid]``
labels, and ``dokimi data schema show cli_routes`` prints it. Help text stays with each
command's parser; the table gives a one-line help only for a route whose parser has none.

A ``paid`` route can call a model or agent harness with some flags. A ``free`` route never does.
A root is ``paid`` if any of its leaves is paid. The sections follow issue #94 §2.1.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from dokimi.cli_flags import FLAG_JOINS, FLAG_MOVES, FlagJoin, FlagMove, retired_reason
from dokimi.llm import is_litellm_route
from dokimi.llm_providers import ANSWER_PROVIDERS, PROVIDER_ALIASES

_MODEL_PROVIDERS = frozenset((*ANSWER_PROVIDERS, *PROVIDER_ALIASES))

SECTIONS: tuple[str, ...] = ("The loop", "Subjects", "Evals", "Analysis and data")

FREE = "free"
PAID = "paid"


@dataclass(frozen=True)
class Root:
    """A top-level name. ``aliases`` are alternative names for it."""

    name: str
    section: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class Leaf:
    """An operation: a parser with no subcommands. ``path`` is its argv, e.g. ``("eval", "score", "pointwise")``."""

    path: tuple[str, ...]
    cost: str
    summary: str | None = None  # one-line help, used only when the parser has none


@dataclass(frozen=True)
class Tombstone:
    """An old argv prefix that now moved: it answers with ``new`` and exits 2, never forwards.

    ``flags`` are inserted after ``new`` in the printed argv, for a move that also sets a flag.

    A group that stays in place (``eval score``) is the exception when no option follows it: see
    ``moved_argv``.
    """

    old: tuple[str, ...]
    new: tuple[str, ...]
    flags: tuple[str, ...] = ()
    # For a move whose argv changes shape (a flag becomes a positional): the argv after ``old``
    # becomes the whole printed argv. It replaces ``new``, ``flags`` and the rest of the argv.
    rewrite: Callable[[list[str]], list[str]] | None = field(default=None, compare=False)


ROOTS: tuple[Root, ...] = (
    Root("evaluate", "The loop"),
    Root("baseline", "The loop"),
    Root("report", "The loop"),
    Root("answers", "The loop"),
    Root("benchmark", "The loop"),
    Root("dashboard", "The loop"),
    Root("arms", "The loop"),
    Root("delivery", "Subjects"),
    Root("subjects", "The loop"),
    Root("tasks", "The loop"),
    Root("agent", "The loop"),
    Root("recheck", "The loop"),
    Root("explore", "The loop"),
    Root("catalog", "Subjects"),
    Root("release", "Subjects"),
    Root("docs", "Subjects"),
    Root("skill", "Subjects"),
    Root("repo", "Subjects"),
    Root("scan", "Subjects"),
    Root("visibility", "Subjects"),
    Root("scorecard", "Subjects"),
    Root("memory", "Subjects"),
    Root("eval", "Evals"),
    Root("content", "Analysis and data"),
    Root("tools", "Analysis and data"),
    Root("trace", "Analysis and data"),
    Root("runs", "Analysis and data"),
    Root("backends", "Analysis and data"),
    Root("data", "Analysis and data"),
)

LEAVES: tuple[Leaf, ...] = (
    Leaf(("delivery", "release"), FREE),
    Leaf(("delivery", "scan"), PAID),
    Leaf(("delivery", "report"), FREE),
    Leaf(("evaluate",), PAID),
    Leaf(("baseline", "save"), FREE),
    Leaf(("baseline", "list"), FREE),
    Leaf(("baseline", "compare"), FREE),
    Leaf(("report", "eval"), FREE),
    Leaf(("report", "generate"), FREE),
    Leaf(("report", "model-compare"), FREE),
    Leaf(("report", "summary"), FREE),
    Leaf(("report", "opportunities"), FREE),
    Leaf(("answers", "generate"), PAID),
    Leaf(("benchmark", "run"), PAID),
    Leaf(("benchmark", "preflight"), FREE),
    Leaf(("benchmark", "batch"), PAID),
    Leaf(("dashboard", "generate"), FREE),
    Leaf(("arms", "run"), PAID),
    Leaf(("arms", "matrix-run"), PAID),
    Leaf(("arms", "plugin-delta"), FREE),
    Leaf(("subjects", "run"), PAID),
    Leaf(("subjects", "evidence"), FREE),
    *(Leaf(("tasks", name), FREE) for name in ("harnesses", "regrade")),
    Leaf(("tasks", "run"), PAID),
    Leaf(("agent", "run"), PAID),
    Leaf(("agent", "replay"), FREE),
    Leaf(("explore", "run"), PAID),
    Leaf(("catalog", "list"), FREE),
    Leaf(("catalog", "show"), FREE),
    Leaf(("catalog", "intents"), FREE),
    Leaf(("catalog", "check"), FREE),
    Leaf(("catalog", "provenance"), FREE),
    Leaf(("catalog", "eval"), FREE),
    Leaf(("catalog", "formats"), FREE),
    Leaf(("catalog", "trigger-probe"), PAID),
    Leaf(("docs", "check"), FREE, "Run the static benchmark spec and save a snapshot"),
    Leaf(("docs", "compare"), FREE, "Compare two saved benchmark snapshots"),
    Leaf(("docs", "llms-txt"), FREE, "Check an llms.txt file: structure, positioning sections, size"),
    Leaf(("content", "novelty", "analyze"), PAID),
    Leaf(("content", "novelty", "atoms"), PAID),
    Leaf(("content", "novelty", "probe"), PAID),
    Leaf(("content", "novelty", "ground"), FREE),
    Leaf(("content", "novelty", "items"), FREE),
    Leaf(("content", "novelty", "view"), FREE),
    Leaf(("content", "novelty", "retest"), FREE),
    Leaf(("skill", "propose"), PAID),
    Leaf(("content", "shorten"), PAID),
    Leaf(("skill", "init"), FREE),
    Leaf(("skill", "create"), FREE),
    Leaf(("skill", "status"), FREE),
    Leaf(("skill", "pilot"), PAID),
    Leaf(("skill", "check"), FREE),
    Leaf(("skill", "routing"), PAID),
    Leaf(("skill", "sensitivity"), PAID),
    Leaf(("catalog", "routing"), PAID),
    Leaf(("catalog", "novelty"), PAID),
    Leaf(("catalog", "routing-compare"), FREE),
    Leaf(("catalog", "repair-receipt"), FREE),
    Leaf(("repo", "scan"), FREE),
    Leaf(("release", "check"), FREE),
    Leaf(("scan", "choice"), PAID),
    *(Leaf(("visibility", name), PAID) for name in ("generate", "review", "run", "usage")),
    *(Leaf(("visibility", name), FREE) for name in ("import-queries", "qualify", "report")),
    *(Leaf(("scan", name), FREE) for name in ("review", "replay")),
    Leaf(("scorecard", "build"), FREE),
    Leaf(("scorecard", "export-findings"), FREE),
    Leaf(("scorecard", "findings"), FREE),
    Leaf(("recheck",), PAID),
    Leaf(("repo", "inspect"), FREE),
    Leaf(("repo", "fetch"), FREE),
    Leaf(("repo", "reach"), PAID),
    Leaf(("repo", "skill-reach"), PAID),
    Leaf(("repo", "budget"), FREE),
    Leaf(("repo", "run"), PAID),
    *(Leaf(("repo", name), FREE) for name in ("report", "compare")),
    Leaf(("repo", "hits", "judge"), PAID),
    Leaf(("repo", "hits", "sheet"), FREE),
    Leaf(("repo", "security"), FREE),
    Leaf(("eval", "inspect"), FREE),
    Leaf(("eval", "check"), FREE),
    Leaf(("eval", "import"), FREE),
    Leaf(("eval", "native-import"), FREE),
    Leaf(("eval", "tasks", "list"), FREE),
    Leaf(("eval", "tasks", "generate"), FREE),
    Leaf(("eval", "tasks", "propose"), FREE),
    Leaf(("eval", "tasks", "interview"), FREE),
    Leaf(("eval", "personas", "discover"), PAID),
    Leaf(("eval", "personas", "validate"), FREE),
    Leaf(("eval", "questions", "generate"), PAID),
    Leaf(("eval", "questions", "analyze"), PAID),
    Leaf(("eval", "questions", "refine"), PAID),
    Leaf(("eval", "questions", "review"), PAID),
    Leaf(("eval", "triggers", "derive"), FREE),
    Leaf(("eval", "triggers", "generate"), PAID),
    Leaf(("eval", "score", "pointwise"), PAID),
    Leaf(("eval", "score", "pairwise"), PAID),
    Leaf(("eval", "score", "panel"), PAID),
    Leaf(("eval", "score", "checklist"), PAID),
    Leaf(("eval", "score", "grounding"), FREE),
    Leaf(("eval", "score", "ragas"), PAID),
    Leaf(("eval", "score", "reference"), PAID),
    Leaf(("eval", "judge", "validate"), PAID),
    Leaf(("eval", "judge", "wording"), PAID),
    Leaf(("eval", "judge", "agreement"), PAID),
    Leaf(("eval", "coverage"), FREE),
    Leaf(("eval", "graph"), PAID),
    Leaf(("eval", "install"), PAID),
    Leaf(("eval", "headroom"), FREE),
    Leaf(("eval", "leak"), FREE),
    Leaf(("eval", "redteam"), PAID),
    Leaf(("eval", "skill-coverage"), PAID),
    Leaf(("data", "export"), FREE),
    Leaf(("data", "import", "docling"), FREE),
    Leaf(("tools", "preference"), PAID),
    *(Leaf(("memory", n), PAID if n in ("dream", "recall") else FREE) for n in (
        "budget", "ground", "probe", "usage", "lint", "brief", "diff", "ingest", "apply", "rollback", "dream", "recall"
    )),
    Leaf(("trace", "inspect"), FREE),
    Leaf(("trace", "consistency"), FREE),
    Leaf(("trace", "prefilter"), FREE),
    Leaf(("runs", "list"), FREE),
    Leaf(("runs", "show"), FREE),
    Leaf(("runs", "rm"), FREE),
    Leaf(("runs", "gc"), FREE),
    Leaf(("runs", "export"), FREE),
    Leaf(("runs", "import"), FREE),
    Leaf(("runs", "baseline", "save"), FREE),
    Leaf(("runs", "baseline", "list"), FREE),
    Leaf(("runs", "baseline", "rm"), FREE),
    Leaf(("backends",), FREE),
    Leaf(("data", "schema", "list"), FREE),
    Leaf(("data", "schema", "show"), FREE),
)

_RETIRED_VALIDATE_OPTIONS: tuple[str, ...] = (
    "--manifest", "--manifest-file", "--cache-dir", "--out", "--json", "--fail-on", "--help",
)
_RETIRED_VALIDATE_VALUE_OPTIONS: frozenset[str] = frozenset({"--manifest", "--manifest-file", "--cache-dir", "--out", "--fail-on"})


def _retired_validate_option(tok: str) -> str | None:
    """The retired `repo validate` option that ``tok`` names: exact, or the one prefix of it that argparse
    would take on that parser. A prefix the retired parser also could not tell apart (``--m``) names none."""
    name = tok.split("=", 1)[0]
    if not name.startswith("--"):
        return None
    if name in _RETIRED_VALIDATE_OPTIONS:
        return name
    hits = [opt for opt in _RETIRED_VALIDATE_OPTIONS if opt.startswith(name)]
    return hits[0] if len(hits) == 1 else None


def _retired_validate_value(token: str) -> bool:
    """Argparse also takes a token containing a space as a value after ruling out options."""
    if _is_plain(token):
        return True
    if " " not in token or token.startswith("-h"):  # -h was the only short option
        return False
    name = token.partition("=")[0]
    return not (name.startswith("--") and any(opt.startswith(name) for opt in _RETIRED_VALIDATE_OPTIONS))


def _repo_validate_argv(rest: list[str]) -> list[str]:
    """The argv `repo validate` moved to (#94 M1). Its ``--out FILE`` wrote the report; the printed argv drops the
    file, since the report is ``--json`` on stdout now (the user redirects stdout to the file).

    Each retired option is printed under its full name, so the new leaf reads it as the retired parser did: its
    prefixes can mean something else there (``--c`` also matches ``--cache`` and ``--cache-root``). A ``--`` ends the options, and
    the rest of the argv is printed as it was given."""
    kept: list[str] = []
    i = 0
    while i < len(rest):
        if rest[i] == "--":
            kept.extend(rest[i:])
            break
        opt = _retired_validate_option(rest[i])
        if opt is None:
            kept.append(rest[i])
            i += 1
            continue
        _, eq, value = rest[i].partition("=")
        nxt = rest[i + 1] if i + 1 < len(rest) else None
        if nxt is not None and opt in _RETIRED_VALIDATE_VALUE_OPTIONS and not eq and _retired_validate_value(nxt):
            args, i = [opt, nxt], i + 2  # argparse: an option is no value; `-` and -1 are
        else:
            args, i = [f"{opt}{eq}{value}"], i + 1
        if opt != "--out":  # --out FILE is dropped: the report is --json on stdout
            kept.extend(args)
    return ["eval", "check", "--schema-only", *kept]


def _explore_list_argv(rest: list[str]) -> list[str]:
    """The argv `explore list` moved to (#94 M1): `--json` is not a flag of `eval tasks list`, so it is not printed."""
    return ["eval", "tasks", "list", "--format", "localization", *(t for t in rest if t != "--json")]


def _novelty_routing_argv(rest: list[str]) -> list[str]:
    """The argv `novelty routing` moved to, given the argv after it (#94 M3).

    ``--all-vs-all`` moves to ``catalog routing ROOT`` (its ``--catalog`` value becomes ROOT), and needs a
    ``--catalog``: a competitors-only call has no replacement. Any other call moves to ``skill routing SKILL``
    (its ``--artifact`` value becomes SKILL, ``--catalog`` becomes ``--against``). A bare ``--competitors``
    path was text, so it moves as ``text:``. ``--repeats`` is ``--reps`` in both. A flag the new leaf does
    not take stays in the printed argv, so the new parser refuses it. A value flag with no value (none
    follows, or a flag does) stays there too. A plain token the retired flags did not take as a value is
    refused, as the retired parser refused it: it had no positionals. An ambiguous prefix raises
    :class:`AmbiguousRetiredFlag`, as no command can refuse it.
    """
    rest = [_retired_spelling(tok) for tok in rest]
    values, kept = _split_routing_argv(rest)
    all_vs_all = "--all-vs-all" in rest
    # argparse keeps the last of a repeated option, so the rewrite does too.
    artifact = [_legacy_artifact(values["--artifact"][-1])] if values["--artifact"] else []
    if all_vs_all:
        if not values["--catalog"]:
            raise RetiredFlagError("novelty routing --all-vs-all without --catalog has no replacement: "
                                   "catalog routing needs a ROOT, and the skills come from it")
        stray = ["--artifact", values["--artifact"][-1]] if values["--artifact"] else []
        return ["catalog", "routing", *values["--catalog"][-1:], *kept, *stray]
    against = ["--against", values["--catalog"][-1]] if values["--catalog"] else []
    return ["skill", "routing", *artifact, *against, *kept]


def _split_routing_argv(rest: list[str]) -> tuple[dict[str, list[str]], list[str]]:
    """The values of --artifact and --catalog, and the argv that stays (the other flags, in order).

    The retired parser had no positionals, so a plain token is refused unless a retired flag took it as
    its value (or --competitors took it). That covers a token after a no-value flag, after the `=` form,
    after `--`, and a leading one.
    """
    values: dict[str, list[str]] = {"--artifact": [], "--catalog": []}
    kept: list[str] = []
    i = 0
    while i < len(rest):
        name, eq, value = rest[i].partition("=")
        if rest[i] == "--":
            if i + 1 < len(rest):
                raise RetiredFlagError(f"unrecognized arguments: {rest[i + 1]}")
            kept.append(rest[i])
            i += 1
        elif name == "--all-vs-all":
            if eq:
                raise RetiredFlagError(f"argument --all-vs-all: ignored explicit argument '{value}'")
            i += 1
        elif name in values:
            i = _take_value_flag(rest, i, name, eq, value, values, kept)
        elif name == "--competitors":
            i = _take_competitors(rest, i, eq, value, kept)
        elif _is_plain(rest[i]):
            raise RetiredFlagError(f"unrecognized arguments: {rest[i]}")
        else:
            i = _take_kept_flag(rest, i, name, eq, value, kept)
    return values, kept


def _take_kept_flag(rest: list[str], i: int, name: str, eq: str, value: str, kept: list[str]) -> int:
    """Keep a flag the new leaf takes (or refuses), and the value it took; returns the next index.

    A value after a retired value flag is kept. A value after any other flag the retired parser did not know
    is refused, as argparse refused it with its value as the extra.
    """
    kept.append("--reps" + eq + value if name == "--repeats" else rest[i])
    i += 1
    if eq or i >= len(rest) or not _is_plain(rest[i]):
        return i
    if name in _RETIRED_VALUE_FLAGS:
        kept.append(rest[i])
        return i + 1
    if name not in _RETIRED_ROUTING_FLAGS:
        raise RetiredFlagError(f"unrecognized arguments: {rest[i - 1]} {rest[i]}")
    return i


# argparse reads a negative number as a value or positional when no option looks like one (none does here).
_NEGATIVE_NUMBER = re.compile(r"-\d+|-\d*\.\d+")


def _is_plain(token: str) -> bool:
    """argparse reads a bare `-`, a negative number, and any token not starting with `-` as a value or positional."""
    return token == "-" or not token.startswith("-") or _NEGATIVE_NUMBER.fullmatch(token) is not None


def _take_value_flag(rest: list[str], i: int, name: str, eq: str, value: str,
                     values: dict[str, list[str]], kept: list[str]) -> int:
    """Take one --artifact or --catalog and its value; returns the next index."""
    if eq:
        if not value:
            raise RetiredFlagError(f"argument {name}: expected one argument")
        values[name].append(value)
        return i + 1
    if i + 1 < len(rest) and _is_plain(rest[i + 1]):
        if not rest[i + 1]:
            raise RetiredFlagError(f"argument {name}: expected one argument")
        values[name].append(rest[i + 1])
        return i + 2
    # No value follows: the flag stays in the printed argv, and the new leaf refuses it, since it has
    # no such flag (its error text is not the retired parser's).
    kept.append(rest[i])
    return i + 1


def _take_competitors(rest: list[str], i: int, eq: str, value: str, kept: list[str]) -> int:
    """Take --competitors and the values that follow it (nargs="+"); a bare path was text. Returns the next index.

    The `=` form takes one value only; a plain token after it is refused by the caller, as argparse refused it.
    """
    if eq:
        if not value:
            raise RetiredFlagError("argument --competitors: expected one argument")
        kept.append(f"--competitors={_legacy_competitor(value)}")
        return i + 1
    kept.append(rest[i])
    i += 1
    while i < len(rest) and _is_plain(rest[i]):
        if not rest[i]:
            raise RetiredFlagError("argument --competitors: expected one argument")
        kept.append(_legacy_competitor(rest[i]))
        i += 1
    return i


# Keep these one-value retired flags. The caller rejects a second plain token after the value.
_RETIRED_VALUE_FLAGS = ("--keep-copies-under", "--max-tokens", "--max-usd", "--model", "--out", "--provider",
                        "--queries", "--queries-by-skill", "--repeats", "--seed")


# The flags `novelty routing` took (its parser allowed any unique prefix of one).
_RETIRED_ROUTING_FLAGS = (
    "--all-vs-all", "--artifact", "--catalog", "--competitors", "--estimate-only",
    "--include-disabled", "--include-invalid", "--keep-copies-under", "--max-tokens", "--max-usd",
    "--model", "--out", "--provider", "--queries", "--queries-by-skill", "--queries-from-headings",
    "--repeats", "--seed",
)


class RetiredFlagError(ValueError):
    """A retired call the retired parser refused, or that has no replacement: no command is printed."""


class AmbiguousRetiredFlag(RetiredFlagError):
    """A prefix that named two retired flags: the retired parser refused it, so no command is printed."""


def _retired_spelling(token: str) -> str:
    """A token with a retired flag's prefix spelt in full, as argparse would have read it.

    An ambiguous prefix raises: the new leaf may take it as one of its own flags (`--c` is
    `--competitors` on `skill routing`), so it cannot be left for the printed command to refuse.
    """
    name, eq, value = token.partition("=")
    if not name.startswith("--") or name in _RETIRED_ROUTING_FLAGS or name == "--":
        return token
    hits = [flag for flag in _RETIRED_ROUTING_FLAGS if flag.startswith(name)]
    if len(hits) > 1:
        raise AmbiguousRetiredFlag(f"ambiguous option: {name} could match {', '.join(hits)}")
    return hits[0] + eq + value if hits else token


def _legacy_artifact(ref: str) -> str:
    """A retired `--artifact` value as the new SKILL: a bare path was always text, so it stays text."""
    return ref if ref.startswith(("skill:", "text:")) else f"text:{ref}"


def _legacy_competitor(ref: str) -> str:
    """A retired `--competitors` value: a bare path was text on the retired command, and is still text."""
    return _legacy_artifact(ref)


# Retired commands point directly to their current paths.
# A bare retired root comes last: the first match wins, and a root matches every path under it.
TOMBSTONES: tuple[Tombstone, ...] = (
    Tombstone(("tasks", "inspect"), ("eval", "inspect")),
    Tombstone(("repo", "tasks", "check"), ("eval", "check")),
    Tombstone(("personas", "discover"), ("eval", "personas", "discover")),
    Tombstone(("personas", "approve"), ("eval", "personas", "validate")),
    Tombstone(("questions", "generate"), ("eval", "questions", "generate")),
    Tombstone(("questions", "analyze"), ("eval", "questions", "analyze")),
    Tombstone(("questions", "refine"), ("eval", "questions", "refine")),
    Tombstone(("questions", "panel-review"), ("eval", "questions", "review")),
    Tombstone(("questions", "import"), ("eval", "import")),
    Tombstone(("tasks", "list"), ("eval", "tasks", "list")),
    Tombstone(("explore", "list"), ("eval", "tasks", "list"), ("--format", "localization"), rewrite=_explore_list_argv),
    Tombstone(("repo", "validate"), ("eval", "check"), ("--schema-only",), rewrite=_repo_validate_argv),
    Tombstone(("catalog", "trigger-set"), ("eval", "triggers", "generate")),
    Tombstone(("eval", "score"), ("eval", "score", "pointwise")),
    Tombstone(("eval", "pairwise"), ("eval", "score", "pairwise")),
    Tombstone(("eval", "panel-score"), ("eval", "score", "panel")),
    Tombstone(("eval", "checklist"), ("eval", "score", "checklist")),
    Tombstone(("eval", "grounding"), ("eval", "score", "grounding")),
    Tombstone(("eval", "ragas"), ("eval", "score", "ragas")),
    Tombstone(("eval", "reference"), ("eval", "score", "reference")),
    Tombstone(("eval", "judge-validity"), ("eval", "judge", "validate")),
    Tombstone(("eval", "judge-wording"), ("eval", "judge", "wording")),
    Tombstone(("eval", "cross-judge"), ("eval", "judge", "agreement")),
    Tombstone(("novelty", "analyze"), ("content", "novelty", "analyze")),
    Tombstone(("novelty", "atoms"), ("content", "novelty", "atoms")),
    Tombstone(("novelty", "probe"), ("content", "novelty", "probe")),
    Tombstone(("novelty", "items"), ("content", "novelty", "items")),
    Tombstone(("novelty", "shorten"), ("content", "shorten")),
    Tombstone(("novelty", "routing"), ("skill", "routing"), rewrite=_novelty_routing_argv),
    Tombstone(("novelty", "view"), ("content", "novelty", "view")),
    Tombstone(("skill", "novelty"), ("content", "novelty")),
    Tombstone(("skill", "shorten"), ("content", "shorten")),
    Tombstone(("catalog", "scan"), ("catalog", "check")),
    Tombstone(("library", "intents"), ("catalog", "intents")),
    Tombstone(("library", "list"), ("catalog", "list"), ("--kind", "product")),
    Tombstone(("library", "show"), ("catalog", "show"), ("--kind", "product")),
    Tombstone(("product", "list"), ("catalog", "list"), ("--kind", "product")),
    Tombstone(("product", "show"), ("catalog", "show"), ("--kind", "product")),
    Tombstone(("subjects", "list"), ("catalog", "list"), ("--kind", "subject")),
    Tombstone(("subjects", "show"), ("catalog", "show"), ("--kind", "subject")),
    Tombstone(("repo", "tasks", "replay"), ("eval", "tasks", "generate"), ("--from", "replay")),
    Tombstone(("repo", "tasks", "authoring"), ("eval", "tasks", "generate"), ("--from", "prs")),
    Tombstone(("context", "trace"), ("trace", "inspect")),
    Tombstone(("context", "consistency"), ("trace", "consistency")),
    Tombstone(("context", "prefilter"), ("trace", "prefilter")),
    Tombstone(("dataset", "export"), ("data", "export")),
    Tombstone(("ingest", "docling"), ("data", "import", "docling")),
    Tombstone(("run",), ("docs", "check")),
    Tombstone(("compare",), ("docs", "compare")),
    # The retired roots: a bare `personas` or `questions` (or its help) points at `eval`.
    Tombstone(("personas",), ("eval", "personas")),
    Tombstone(("questions",), ("eval", "questions")),
    Tombstone(("context",), ("trace",)),
    Tombstone(("library",), ("catalog",)),
    Tombstone(("product",), ("catalog",)),
    Tombstone(("dataset",), ("data", "export")),
    Tombstone(("ingest",), ("data", "import")),
    Tombstone(("novelty",), ("content", "novelty")),
)

SCHEMA_VERSION = "cli_routes.v1"


def _leaf(path: tuple[str, ...]) -> Leaf | None:
    return next((leaf for leaf in LEAVES if leaf.path == path), None)


def cost_of(path: tuple[str, ...]) -> str | None:
    """``free`` or ``paid`` for a leaf or a root; None for a route the table does not know."""
    leaf = _leaf(path)
    if leaf is not None:
        return leaf.cost
    under = [leaf for leaf in LEAVES if leaf.path[: len(path)] == path]
    if not under:
        return None
    return PAID if any(leaf.cost == PAID for leaf in under) else FREE


def summary_of(path: tuple[str, ...]) -> str | None:
    """The table's fallback one-line help for a route whose parser has none."""
    leaf = _leaf(path)
    return leaf.summary if leaf is not None else None


def _canonical(path: tuple[str, ...]) -> tuple[str, ...]:
    """``path`` with its first word replaced by the root name when that word is an alias."""
    return _resolve(path) or path


def moved_argv(
    argv: list[str], tombstones: tuple[Tombstone, ...] | None = None
) -> list[str] | None:
    """The argv a tombstone rewrites ``argv`` to, or None when no tombstone matches its start.

    An alias typed on the command line (``product`` for ``library``) matches the root's tombstones.
    A path that is itself a live leaf under the old prefix is not a tombstone: ``eval score
    pointwise`` is live even though ``eval score`` moved there.
    """
    canon = _canonical(tuple(argv))
    live = {leaf.path for leaf in LEAVES}
    for tomb in TOMBSTONES if tombstones is None else tombstones:
        n = len(tomb.old)
        if canon[:n] != _canonical(tomb.old):
            continue
        if any(canon[:k] in live for k in range(n + 1, len(canon) + 1)):
            continue
        # A group that stays under its own name (`eval score` -> `eval score pointwise`) keeps its help.
        # A plain word after it is a mistyped leaf (argparse names the choices); an option is an old call.
        if tomb.new[:n] == _canonical(tomb.old) and (
            all(a in ("-h", "--help") for a in argv[n:]) or not argv[n].startswith("-")
        ):
            continue
        if tomb.rewrite is not None:
            return tomb.rewrite(list(argv[n:]))
        return [*tomb.new, *tomb.flags, *argv[n:]]
    return None


def _joined_flag_spans(tokens: list[str], join: FlagJoin) -> list[tuple[int, int, str, str]]:
    spans: list[tuple[int, int, str, str]] = []  # (index, width, flag, value) for each flag with a value
    i = 0
    while i < len(tokens) and tokens[i] != "--":
        name, equals, value = tokens[i].partition("=")
        if name in (join.provider, join.model, join.new):
            if equals:
                spans.append((i, 1, name, value))
                i += 1
            elif i + 1 < len(tokens) and _is_plain(tokens[i + 1]):
                spans.append((i, 2, name, tokens[i + 1]))
                i += 2
            else:
                i += 1  # no value: argparse reports it
        else:
            i += 1
    return spans


def _joined_model(provider: str, model: str, *, replacement: bool) -> str:
    prefix, slash, _ = model.partition("/")
    if not provider or (replacement and slash and prefix in _MODEL_PROVIDERS):
        return model
    if provider == "openai" and slash and prefix not in _MODEL_PROVIDERS and is_litellm_route(prefix):
        # The bare LiteLLM route keeps the OpenAI adapter. Adding openai/
        # would force an OpenAI-compatible endpoint instead of the named route.
        return model
    return f"{provider}/{model}"


def _fold_provider(tokens: list[str], join: FlagJoin) -> list[str] | None:
    """Fold a retired provider and the last old or new model flag into one model reference."""
    spans = _joined_flag_spans(tokens, join)
    providers = [span for span in spans if span[2] == join.provider]
    if not providers:
        return None
    models = [span for span in spans if span[2] != join.provider]
    at, _, flag, model = models[-1] if models else (providers[-1][0], 0, join.model, "<MODEL>")
    replacement = flag == join.new != join.model
    ref = _joined_model(providers[-1][3], model, replacement=replacement)
    drop: set[int] = set()
    for index, width, _, _ in spans:
        drop.update(range(index, index + width))
    out: list[str] = []
    for index, token in enumerate(tokens):
        if index == at:
            out.extend([join.new, ref])
        if index not in drop:
            out.append(token)
    return out


def _split_flag(tokens: list[str], i: int, equals: str, value: str, move: FlagMove) -> tuple[list[str], int]:
    """The new flag repeated once per item of a split old flag's value, and the index after it."""
    if equals:
        raw, nxt = value, i + 1
    elif i + 1 < len(tokens):
        raw, nxt = tokens[i + 1], i + 2
    else:
        raw, nxt = "", i + 1
    out: list[str] = []
    for item in (part.strip() for part in raw.split(move.split)):
        if item:
            out.extend([move.new, item])
    return out, nxt


def _last_split_flags(tokens: Sequence[str], moves: Sequence[FlagMove]) -> dict[str, int]:
    """Find the final occurrence of each retired list flag before the positional separator."""
    split = {move.old for move in moves if move.split}
    last: dict[str, int] = {}
    for index, token in enumerate(tokens):
        if token == "--":
            break
        name = token.partition("=")[0]
        if name in split:
            last[name] = index
    return last


def moved_flags_argv(argv: Sequence[str]) -> list[str] | None:
    """``argv`` with each moved spelling rewritten to its new one, or None when none moved.

    A provider and a model that moved together (``--provider X --model M``) fold into one
    ``--model X/M`` first; a flag that moved alone is renamed; the final value of a split
    flag (``--judges a,b``) becomes one flag per item.

    A move can land on a spelling that moves again (``--out-json`` -> ``--out`` -> ``--out-dir`` on a directory leaf),
    so the rewrite repeats. A cycle in FLAG_MOVES would repeat forever: the loop stops after one step per move.
    A flag of RETIRED_FLAGS on its leaf has no new spelling: it raises :class:`RetiredFlagError` with the reason.
    """
    rewritten = list(argv)
    moved = False
    for _ in range(len(FLAG_MOVES)):
        step = _move_once(rewritten)
        if step is None:
            break
        rewritten, moved = step, True
    return rewritten if moved else None


def _move_once(argv: list[str]) -> list[str] | None:
    """``argv`` with each moved spelling rewritten once, or None when none moved."""
    canon = _canonical(tuple(argv))
    leaf = max((leaf.path for leaf in LEAVES if canon[: len(leaf.path)] == leaf.path),
               key=len, default=())
    if (why := retired_reason(argv[len(leaf):], leaf)) is not None:
        raise RetiredFlagError(why)  # a flag with no new spelling to print (#2000)
    changed = False
    tokens = list(argv)
    for join in FLAG_JOINS:
        if join.leaves and leaf not in join.leaves:
            continue
        folded = _fold_provider(tokens, join)
        if folded is not None:
            tokens, changed = folded, True
    moves = [move for move in FLAG_MOVES if not move.leaves or leaf in move.leaves]
    last_split = _last_split_flags(tokens, moves)
    out: list[str] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token == "--":  # the end of options: what follows is positional
            out.extend(tokens[i:])
            break
        name, equals, value = token.partition("=")
        move = next((m for m in moves if name == m.old), None)
        if move is None:
            out.append(token)
            i += 1
            continue
        changed = True
        if move.split:
            original = i
            items, i = _split_flag(tokens, i, equals, value, move)
            if original == last_split[name]:
                out.extend(items)
            continue
        items, i = move.rewrite(tokens, i, equals, value)
        out.extend(items)
    return out if changed else None


def moved_text(argv: list[str]) -> str:
    """The line a tombstone prints: the new command with the argv rewritten."""
    return "moved: " + shlex.join(["dokimi", *argv])


def _resolve(path: tuple[str, ...]) -> tuple[str, ...] | None:
    """``path`` with its first word resolved from an alias to its root; None if no root has it."""
    if not path:
        return None
    heads = {name: root.name for root in ROOTS for name in (root.name, *root.aliases)}
    head = heads.get(path[0])
    return None if head is None else (head, *path[1:])


def _is_route(path: tuple[str, ...]) -> bool:
    """True when argv ``path`` names a root or an alias, or a group or leaf under one.

    ``moved_argv`` matches by prefix and skips a live leaf, so a tombstone on a group shadows
    the argv under it that is not a live leaf.
    """
    full = _resolve(path)
    return full is not None and any(leaf.path[: len(full)] == full for leaf in LEAVES)


def _extends_a_leaf(path: tuple[str, ...]) -> bool:
    """True when ``path`` is longer than a live leaf it starts with: the leaf takes it as arguments."""
    full = _resolve(path)
    return full is not None and any(
        len(leaf.path) < len(full) and full[: len(leaf.path)] == leaf.path for leaf in LEAVES
    )


def tombstone_problems(tombstones: tuple[Tombstone, ...] | None = None) -> list[str]:
    """Why a tombstone is wrong: its old path is still a live route, or it points nowhere."""
    problems = []
    for tomb in TOMBSTONES if tombstones is None else tombstones:
        if not tomb.old or tomb.old[0].startswith("-"):  # an empty path matches every argv
            problems.append(f"{' '.join(tomb.old) or '(empty)'} is not a command path")
        # A group the move leaves in place (`eval score`) is a route, but not an old one.
        # Only a group of two or more words can stay in place; a whole root or alias cannot.
        stays = len(tomb.old) > 1 and tomb.new[: len(tomb.old)] == _canonical(tomb.old)
        if _is_route(tomb.old) and not stays:
            problems.append(f"{' '.join(tomb.old)} is still a live route")
        if _extends_a_leaf(tomb.old):
            problems.append(f"{' '.join(tomb.old)} extends a live route and would shadow it")
        if not _is_route(tomb.new):
            problems.append(
                f"{' '.join(tomb.old)} points at {' '.join(tomb.new)}, which is not a route"
            )
    return problems


def document() -> dict:
    """The table as JSON, for ``dokimi data schema show cli_routes``."""
    return {
        "schema_version": SCHEMA_VERSION,
        "sections": list(SECTIONS),
        "roots": [
            {
                "name": root.name,
                "section": root.section,
                "aliases": list(root.aliases),
                "cost": cost_of((root.name,)),
            }
            for root in ROOTS
        ],
        "leaves": [{"path": list(leaf.path), "cost": leaf.cost} for leaf in LEAVES],
        "tombstones": [
            {"old": list(tomb.old), "new": list(tomb.new), "flags": list(tomb.flags)} for tomb in TOMBSTONES
        ],
    }
