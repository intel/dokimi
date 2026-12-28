# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""One flag vocabulary: each concept, its canonical spellings, types and banned synonyms.

This is the registry of issue #94 §2.4 (stage F1a). A leaf adds a registry flag with ``add``;
``FLAG_MOVES`` tombstones the old spellings of a concept that moved (F1b, one concept per PR).
The contract test in ``tests/test_cli_flags.py`` runs in strict mode (F1c): a banned synonym
fails the build unless it is a ``FLAG_MOVES`` tombstone or has a reason row in
``tests/data/cli_flags_allowlist.txt``, and a local flag ending in a stem the registry owns
fails unless it has one. The same test also compares every use of a canonical
spelling with its registry row: switch or value (``kind``), metavar (``value``), choices and
type (``int``, ``float`` and ``usd`` rows). ``meaning_clashes`` in ``tests/test_cli_flags.py`` says what is compared; a
flag's repeatability is not compared.

A concept is one row of the §2.4 audit. Its ``canonical`` spellings are the ones new
commands use. ``banned`` lists the synonyms the audit found for it. A banned spelling
with an empty ``canonical`` tuple is not enforced: the concept has no decided spelling
yet.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable
from dataclasses import dataclass

__all__ = [
    "CONCEPTS",
    "FLAG_MOVES",
    "OWNED_STEMS",
    "RETIRED_FLAGS",
    "Concept",
    "Flag",
    "FlagMove",
    "JoinedValues",
    "RetiredFlag",
    "add",
    "registry_problems",
    "retired_reason",
]


@dataclass(frozen=True)
class Flag:
    """One canonical spelling of a concept.

    ``value`` is the metavar shown in help (``""`` for a boolean flag), ``kind`` the type
    the flag takes (``path``, ``model_ref``, ``int``, ``float``, ``usd``, ``choice``,
    ``flag`` or ``text``), ``repeatable`` whether it may be given more than once.
    """

    spelling: str
    value: str = ""
    kind: str = "text"
    repeatable: bool = False
    meaning: str = ""


@dataclass(frozen=True)
class Concept:
    """A concept with one meaning across the CLI, its spellings and its banned synonyms.

    ``api_kwarg``, ``env`` and ``plan_field`` name the same concept in ``dokimi.api``, the
    environment and ``plan.v1``. Only ``spend`` has them so far: §2.4 names them there.
    """

    name: str
    help: str
    canonical: tuple[Flag, ...]
    banned: tuple[str, ...] = ()
    api_kwarg: str | None = None
    env: str | None = None
    plan_field: str | None = None
    note: str = ""


_MODEL_REF = "model_ref"

CONCEPTS: tuple[Concept, ...] = (
    Concept(
        name="model",
        help="the model under test",
        canonical=(Flag("--model", "PROVIDER/MODEL", _MODEL_REF,
                        meaning="the model under test; repeatable where several are allowed"),),
        banned=("--provider", "--work-model"),
    ),
    Concept(
        name="coding_agent",
        help="the coding agent, its model route, and the archived run to replay",
        canonical=(
            Flag("--agent", "AGENT=MODEL", repeatable=True),
            Flag("--route", "litellm|bedrock", "choice"),
            Flag("--endpoint", "URL"),
            Flag("--key-env", "ENV_VAR"),
            Flag("--profile", "PROFILE", "choice", meaning="the archived pilot product"),
        ),
    ),
    Concept(
        name="usage_evidence",
        help="AI-Ready controls, task catalogs and task groups",
        canonical=(
            Flag("--controls", kind="flag"),
            Flag("--controls-report", "PATH", "path"),
            Flag("--evals", "PATH", "path", meaning="the eval catalog whose need labels are already covered"),
            Flag("--group", "GROUP", "choice", meaning="the checklist Usage group of proposed tasks"),
            Flag("--helper", "NAME=DIR", repeatable=True, meaning="a shipping helper to measure in a separate arm"),
            Flag("--compare", "EDITED=ORIGINAL", repeatable=True,
                 meaning="two helpers whose paired task effect is reported: an edited skill and its original"),
        ),
    ),
    Concept(
        name="visibility",
        help="AI-Ready visibility inputs, web search routes and human sample",
        canonical=(
            Flag("--answer-key", "PATH", "path"),
            Flag("--web-route", "PROVIDER=URL", repeatable=True),
            Flag("--web-key-env", "PROVIDER=ENV", repeatable=True),
            Flag("--human-sample", "N", "int"),
            Flag("--notes", "PATH", "path"),
            Flag("--context7-index", "ORG/REPO"),
        ),
    ),
    Concept(
        name="scorecard",
        help="evidence inputs and component scope for an AI-Ready card",
        canonical=(
            Flag("--component", "COMPONENT"),
            Flag("--release", "PATH", "path"),
            Flag("--coverage", "PATH", "path"),
            Flag("--agents", "PATH", "path"),
            Flag("--choice", "PATH", "path"),
            Flag("--previous-choice", "PATH", "path", repeatable=True),
            Flag("--pilot", "PATH", "path"),
        ),
    ),
    Concept(
        name="findings",
        help="AI-Ready findings, their history and a targeted re-test",
        canonical=(
            Flag("--findings", "PATH", "path"),
            Flag("--evidence", "PATH", "path"),
            Flag("--release-spec", "PATH", "path"),
            Flag("--previous", "PATH", "path"),
            Flag("--issue-drafts", kind="flag"),
            Flag("--publish", kind="flag"),
            Flag("--cwd", "DIR", "path"),
            Flag("--pass-env", "NAME", repeatable=True),
        ),
    ),
    Concept(
        name="role_models",
        help="the model a role runs on: judge, extractor, escalation, fill, RAGAS",
        canonical=(
            Flag("--judge", "PROVIDER/MODEL", _MODEL_REF, repeatable=True,
                 meaning="the judge; repeated, it is a panel on the commands that take several (novelty, catalog, "
                         "eval judge agreement); elsewhere a repeat replaces the earlier one"),
            Flag("--judge-aggregate", "{median,majority,unanimous}", "choice",
                 meaning="how a judge panel's verdicts become one"),
            Flag("--extract-model", "PROVIDER/MODEL", _MODEL_REF),
            Flag("--escalate-model", "PROVIDER/MODEL", _MODEL_REF),
            Flag("--fill-model", "PROVIDER/MODEL", _MODEL_REF),
            Flag("--ragas-model", "PROVIDER/MODEL", _MODEL_REF),
        ),
        banned=("--judge-model", "--judge-provider", "--judges", "--judge-panel",
                "--judge-configs", "--extract-provider"),
        note="A role the audit does not list uses --ROLE-model P/M. The --escalate-*, --fill-* "
             "and --ragas-* spellings are not enumerated in the audit; F1b lists them.",
    ),
    Concept(
        name="sampling",
        help="temperature and seed",
        canonical=(
            Flag("--temperature", "FLOAT", "float"),
            Flag("--seed", "N", "int", meaning="the resolved seed is recorded in every run"),
        ),
        note="A role's temperature uses --ROLE-temperature.",
    ),
    Concept(
        name="arm",
        help="a variant of the subject",
        canonical=(Flag("--arm", "[NAME=]REF", "text", repeatable=True,
                        meaning="a variant; docs:SOURCE for a documentation arm"),),
        banned=("--arms",),
    ),
    Concept(
        name="context-framing",
        help="the context preamble a novelty measurement puts before the artifact",
        canonical=(Flag("--context-framing", "reference|neutral", "choice",
                        meaning="neutral says the text may be irrelevant (the placebo-abstention control)"),),
    ),
    Concept(
        name="judge-context",
        help="what the judge is shown about an arm's treatment material",
        canonical=(Flag("--judge-context", "{arm,baseline}", "choice",
                        meaning="baseline shows the judge no material on any arm, the context a baseline arm's judge sees"),),
    ),
    Concept(
        name="cell",
        help="one cell of a matrix",
        canonical=(Flag("--cell", "k=v,...", "text", repeatable=True),),
        banned=("--matrix-cell", "--matrix-cells"),
    ),
    Concept(
        name="baseline",
        help="the run or arm a comparison is made against",
        canonical=(
            Flag("--baseline", "RUN|baseline:NAME|FILE", "text"),
            Flag("--baseline-arm", "NAME", "text"),
            Flag("--expect-previous", "RUN_ID", "text",
                 meaning="save a baseline only while it points to this run (compare-and-swap)"),
            Flag("--as", "NAME", "text", meaning="the baseline to point at the run runs import writes"),
        ),
        banned=("--baseline-json", "--plugin-json", "--base"),
    ),
    Concept(
        name="harness",
        help="the coding harness, and its executable",
        canonical=(
            Flag("--harness", "NAME", "text", repeatable=True),
            Flag("--bin", "NAME=PATH", "path", repeatable=True),
        ),
        banned=("--harnesses", "--work-harnesses"),
    ),
    Concept(
        name="reps",
        help="repetitions per cell",
        canonical=(Flag("--reps", "N", "int"),),
        banned=("--repeats", "--work-repeats", "--multi-run", "--trials"),
    ),
    Concept(
        name="against",
        help="the root of the skills a skill is measured against",
        canonical=(Flag("--against", "ROOT", "path"),),
        banned=(),
    ),
    Concept(
        name="concurrency",
        help="how much runs at once",
        canonical=(
            Flag("--concurrency", "N", "int"),
            Flag("-j", "N", "int", meaning="short form of --concurrency"),
        ),
        banned=("--jobs",),
    ),
    Concept(
        name="spend",
        help="caps on paid calls, in USD or in calls",
        canonical=(
            Flag("--max-usd", "X", "usd", meaning="the cap on the whole command"),
            Flag("--max-usd-per-cell", "X", "usd"),
            Flag("--max-cells", "N", "int"),
            Flag("--max-calls", "N", "int", meaning="the cap on model calls, for a provider with no price"),
            Flag("--budget-ledger", "FILE", "path", meaning="one ledger shared across commands"),
        ),
        banned=("--max-cost-usd", "--max-batch-usd", "--budget"),
        api_kwarg="max_usd",
        env="DOKIMI_MAX_USD",
        plan_field="budget.max_usd",
        note="A CLI cap can lower the plan cap and never raise it.",
    ),
    Concept(
        name="dry_run",
        help="estimate without spending",
        canonical=(Flag("--dry-run", kind="flag", meaning="estimate, make no paid call"),),
        banned=("--estimate-only", "--work-dry-run"),
    ),
    Concept(
        name="checkpoint",
        help="resume an interrupted run from a checkpoint",
        canonical=(Flag("--resume-from", "FILE", "path"),),
    ),
    Concept(
        name="tokens",
        help="token caps and token budget fractions",
        canonical=(
            Flag("--max-output-tokens", "N", "int", meaning="the output ceiling of each model call"),
            Flag("--retrieval-tokens", "N", "int", meaning="the tokens of docs retrieved per question"),
            Flag("--token-budgets", "F [F ...]", "float",
                 meaning="target token fractions for shortening candidates"),
            Flag("--token-budget", "N", "int",
                 meaning="the estimated-token ceiling of a static size check (docs llms-txt)"),
        ),
        banned=("--max-tokens", "--budgets"),
        note="--max-tokens meant retrieval in four leaves and output in eleven; FLAG_MOVES moves each leaf "
             "by what its code does.",
    ),
    Concept(
        name="output",
        help="where results go, and the machine-readable form",
        canonical=(
            Flag("--out", "FILE", "path", meaning="the primary artifact, always a file"),
            Flag("-o", "FILE", "path", meaning="short form of --out"),
            Flag("--out-dir", "DIR", "path", meaning="the run directory"),
            Flag("--candidate-dir", "DIR", "path", meaning="a written skill or patch"),
            Flag("--json", kind="flag", meaning="cli_output.v1 on stdout"),
            Flag("--format", "FORMAT", "choice", meaning="a render format only"),
        ),
        banned=("--output", "--out-json", "--out-md", "--output-dir", "--results-dir",
                "--items-out", "--no-json", "--view-format"),
    ),
    Concept(
        name="fail_on",
        help="exit non-zero on warnings or failures",
        canonical=(Flag("--fail-on", "{warn,fail}", "choice"),),
        banned=("--strict", "--fail-on-warning", "--fail-on-error", "--fail-on-fail"),
        note="A leaf takes the values it can gate on: warn, fail, or both. --strict stays where it "
             "gates a verdict (an exit code of its own), not a finding level; the allowlist says why.",
    ),
    Concept(
        name="run_name",
        help="the identity of a run directory",
        canonical=(Flag("--name", "NAME", "text"),),
        banned=("--run-id", "--run-ids", "--batch"),
    ),
    Concept(
        name="retention",
        help="which runs housekeeping removes and which it keeps",
        canonical=(
            Flag("--older-than", "AGE", "text", meaning="runs whose newest artifact is older than AGE (30d)"),
            Flag("--keep-baselines", kind="flag", meaning="keep the runs a saved baseline holds"),
        ),
    ),
    Concept(
        name="network",
        help="network policy, per phase",
        canonical=(Flag("--network", "[PHASE=]MODE[:hosts]", "text"),),
        banned=("--agent-network", "--build-network"),
    ),
    Concept(
        name="suite",
        help="a suite manifest: tasks whose base is in another repository (contract §2.1)",
        canonical=(Flag("--suite", "PATH", "text", meaning="the suite file, in the eval tree"),
                   Flag("--allow-floating-suite-revs", kind="flag",
                        meaning="resolve a branch or tag of a suite repository when the run starts")),
    ),
    Concept(
        name="online",
        help="network checks of the packages and links a catalog's skills or a repository's guidance name, opt in",
        canonical=(Flag("--online", kind="flag", meaning="also check packages and links over the network"),),
        banned=(),
    ),
    Concept(
        name="timeout",
        help="time limits, per phase",
        # F1b adds the phase prefix (#94 §2.4): the phases are the network's (build, solve, verify).
        # A bare SEC is the agent run (solve). The value is seconds with an optional phase prefix.
        canonical=(Flag("--timeout", "[PHASE=]SEC", "int"),),
        banned=("--grade-timeout", "--build-timeout"),
    ),
    Concept(
        name="cache",
        help="caches, shared or per name",
        canonical=(
            Flag("--cache-dir", "DIR", "path"),
            Flag("--cache", "NAME=DIR", "text", repeatable=True),
        ),
        banned=("--cache-root",),
    ),
    Concept(
        name="environment",
        help="the working directory and how the agent is delegated to",
        canonical=(
            Flag("--work-dir", "DIR", "path"),
            Flag("--delegation", "native|none", "choice"),
        ),
    ),
    Concept(
        name="inputs",
        help="what a run reads; the subject itself is a positional",
        canonical=(
            Flag("--tasks", "DIR|FILE", "path"),
            Flag("--corpus", "FILE", "path", meaning="a saved external source corpus"),
            Flag("--fixture", kind="flag", meaning="replay recorded agent answers"),
            Flag("--task", "ID", "text", repeatable=True, meaning="a filter on --tasks"),
            Flag("--questions", "FILE", "path"),
            Flag("--answers", "FILE", "path"),
            Flag("--registry", "FILE", "path"),
            Flag("--from", "RUN", "text"),
            Flag("--ledger", "FILE", "path"),
            Flag("--index", "FILE", "path", meaning="a SCIP code index of the tree"),
        ),
        banned=("--product", "--library", "--libraries", "--target", "--root", "--repo-root",
                "--tasks-root", "--subjects-root", "--questions-root", "--questions-from",
                "--atoms", "--novelty-artifact", "--from-eval", "--custom-questions"),
        note="The subject is a positional. --product, --library and --target name it, so new "
             "commands do not use them.",
    ),
    Concept(
        name="repository_identity",
        help="the logical repository that identifies findings across stored artifacts",
        canonical=(Flag("--repository", "OWNER/REPO", "text"),),
    ),
    Concept(
        name="upstream",
        help="the upstream copies a skill is matched against (catalog provenance)",
        canonical=(
            Flag("--upstream", "CHECKOUT", "path", repeatable=True,
                 meaning="a local git checkout of an upstream; its history gives the versions"),
            Flag("--upstream-manifest", "FILE", "path", repeatable=True,
                 meaning="a dokimi.upstream.v1 JSON manifest of one upstream"),
        ),
    ),
    Concept(
        name="catalog_impact",
        help="the local base revision for catalog change selection",
        canonical=(Flag("--changed-from", "REF", "text"),),
    ),
    Concept(
        name="retrieval",
        help="documentation retrieval",
        canonical=(
            Flag("--top-k", "N", "int"),
            Flag("--rerank-threshold", "X", "float"),
        ),
        banned=("--doc-source", "--context7-id"),
        note="A documentation source is an arm: --arm docs:SOURCE.",
    ),
    Concept(
        name="api_header",
        help="a C header whose declared names a veto may check",
        canonical=(Flag("--header", "PATH", "path", repeatable=True,
                        meaning="a C header of the API (glob ok)"),),
        note="Used with --prefix (and --shared-lib) by content novelty ground.",
    ),
    Concept(
        name="shared_library",
        help="a shared library whose exported symbols a veto may check",
        canonical=(Flag("--shared-lib", "PATH", "path", repeatable=True,
                        meaning="a shared library whose exported (nm -D) names are known"),),
        note="Used with --prefix (and --header) by content novelty ground.",
    ),
    Concept(
        name="symbol_prefix",
        help="the C identifier prefix that scopes the names a veto checks",
        canonical=(Flag("--prefix", "PREFIX", "text", repeatable=True,
                        meaning="a C identifier prefix ending in '_' (cblas_)"),),
    ),
    Concept(
        name="force",
        help="re-run over existing output",
        canonical=(Flag("--force", kind="flag"),),
        banned=("--force-regen",),
    ),
    Concept(
        name="container",
        help="the docker containers a repo command starts: the first part of their names and their CPU cap",
        canonical=(
            Flag("--container-prefix", "PREFIX", "text",
                 meaning="the first part of each container's name, in place of dokimi"),
            Flag("--cpus", "N", "float", meaning="docker --cpus for each container a run starts"),
        ),
    ),
    Concept(
        name="policy",
        help="the gate policy and the statistics of a comparison",
        canonical=(
            Flag("--policy", "FILE|NAME", "text"),
            Flag("--method", "NAME", "text"),
            Flag("--unit", "NAME", "text"),
            Flag("--contrast", "NAME", "text"),
            Flag("--correction", "{holm,bh}", "choice",
                 meaning="the multiple-comparison correction across arms or runs: holm (family-wise) or bh (FDR)"),
        ),
        banned=("--stats-correction",),
    ),
)

# Stems that only the registry may use for a local flag. F1c enforces this; F1a only lists them.
OWNED_STEMS: tuple[str, ...] = (
    "out", "model", "judge", "usd", "budget", "token", "reps", "json", "format", "strict",
)


def registry_problems(concepts: Iterable[Concept] = CONCEPTS) -> list[str]:
    """Self-check of the registry data: empty when it is consistent."""
    concepts = tuple(concepts)
    problems: list[str] = []
    canonical_owner: dict[str, str] = {}
    banned_owner: dict[str, str] = {}
    for concept in concepts:
        for flag in concept.canonical:
            if not flag.spelling.startswith("-"):
                problems.append(f"{concept.name}: canonical `{flag.spelling}` is not an option")
            if flag.spelling in canonical_owner:
                problems.append(f"`{flag.spelling}` is canonical in both "
                                f"{canonical_owner[flag.spelling]} and {concept.name}")
            canonical_owner[flag.spelling] = concept.name
    for concept in concepts:
        for spelling in concept.banned:
            banned_owner.setdefault(spelling, concept.name)
            if not spelling.startswith("--"):
                problems.append(f"{concept.name}: banned `{spelling}` is not a long option")
            if spelling in canonical_owner:
                problems.append(f"`{spelling}` is canonical in {canonical_owner[spelling]} and "
                                f"banned in {concept.name}")
            if banned_owner[spelling] != concept.name:
                problems.append(f"`{spelling}` is banned in both {banned_owner[spelling]} and "
                                f"{concept.name}")
    return problems


class JoinedValues(argparse.Action):
    """A repeatable flag whose values join with commas: ``--arm a --arm b,c`` is ``a,b,c``."""

    def __call__(self, parser, namespace, values, option_string=None):
        prior = getattr(namespace, self.dest, None)
        setattr(namespace, self.dest, values if prior is None else f"{prior},{values}")


def add(parser: argparse.ArgumentParser | argparse._MutuallyExclusiveGroup, concept: str,
        *args: str, **kwargs: object) -> argparse.Action:
    """Add a flag of ``concept`` to ``parser``. Every option string must be a canonical spelling of it."""
    spellings = {flag.spelling for c in CONCEPTS if c.name == concept for flag in c.canonical}
    if not spellings:
        raise KeyError(f"no concept named {concept!r} in the flag registry")
    for option in args:
        if option.startswith("-") and option not in spellings:
            raise ValueError(f"`{option}` is not a canonical spelling of `{concept}`")
    return parser.add_argument(*args, **kwargs)  # type: ignore[arg-type]


@dataclass(frozen=True)
class FlagMove:
    """An old spelling that moved: argv that uses it is tombstoned (exit 2, prints the new argv).

    ``leaves`` limits the move to those leaves (their argv paths), for a spelling that keeps
    another meaning on other leaves. The empty tuple means every leaf. ``prefix`` is put in front
    of the old value: ``--build-timeout 5`` is ``--timeout build=5``.
    """

    old: str
    new: str
    leaves: tuple[tuple[str, ...], ...] = ()
    prefix: str = ""
    split: str = ""  # a value that held several items (``--judges a,b``) becomes one ``new`` per item

    def rewrite(self, tokens: list[str], index: int, equals: str, value: str) -> tuple[list[str], int]:
        """Rewrite a single-value flag, consuming its next token when a prefix requires it."""
        if not self.prefix:
            return [self.new if "=" in self.new else f"{self.new}{equals}{value}"], index + 1
        if equals:
            return [f"{self.new}={self.prefix}{value}"], index + 1
        if index + 1 < len(tokens) and not tokens[index + 1].startswith("-"):
            return [self.new, self.prefix + tokens[index + 1]], index + 2
        return [self.new, self.prefix], index + 1


@dataclass(frozen=True)
class RetiredFlag:
    """A flag the leaves took and no longer take, with no spelling to move to: argv that uses it exits 2 with ``why``.

    ``leaves`` are the argv paths it is retired on; the same spelling is live on other leaves.
    """

    old: str
    why: str
    leaves: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class FlagJoin:
    """Two old flags that became one value: ``provider`` and ``model`` are now ``new PROVIDER/MODEL``.

    A provider with no model gets the placeholder ``<MODEL>`` in the printed argv. ``leaves`` limits
    the join as in ``FlagMove``; the empty tuple means every leaf.
    """

    provider: str
    model: str
    new: str
    leaves: tuple[tuple[str, ...], ...] = ()


# Leaves whose --provider moved into --model. Harness model strings keep their prior interface.
MODEL_MOVED_LEAVES: tuple[tuple[str, ...], ...] = (
    ("answers", "generate"), ("arms", "run"), ("arms", "matrix-run"),
    ("benchmark", "batch"), ("benchmark", "preflight"), ("benchmark", "run"),
    ("catalog", "novelty"), ("catalog", "routing"), ("delivery", "scan"),
    ("eval", "personas", "discover"), ("eval", "questions", "analyze"),
    ("eval", "questions", "generate"), ("eval", "questions", "review"),
    ("eval", "score", "panel"), ("eval", "triggers", "generate"), ("evaluate",),
    ("content", "novelty", "analyze"), ("content", "novelty", "atoms"), ("content", "novelty", "probe"),
    ("skill", "propose"), ("skill", "routing"), ("content", "shorten"), ("skill", "sensitivity"),
    ("subjects", "run"), ("tools", "preference"), ("memory", "dream"), ("memory", "recall"),
    ("visibility", "generate"), ("visibility", "repair-controls"), ("visibility", "review"), ("visibility", "run"),
)


# Leaves whose judge was ``--judge-model``/``--judge-provider``; now ``--judge PROVIDER/MODEL`` (issue #94 F1b).
# arms run, arms matrix-run, subjects run and novelty keep both spellings: there ``--judge`` is a switch or a panel.
JUDGE_MOVED_LEAVES: tuple[tuple[str, ...], ...] = (
    ("benchmark", "run"), ("benchmark", "preflight"), ("benchmark", "batch"),
    ("eval", "judge", "validate"), ("eval", "judge", "wording"),
    ("eval", "score", "checklist"), ("eval", "score", "pairwise"),
    ("eval", "score", "pointwise"), ("eval", "score", "reference"),
    ("evaluate",), ("skill", "propose"),
)


FLAG_JOINS: tuple[FlagJoin, ...] = (
    # Model concept (F1b): the provider moved into the model value, `--model PROVIDER/MODEL`.
    FlagJoin("--provider", "--model", "--model", leaves=MODEL_MOVED_LEAVES),
    FlagJoin("--judge-provider", "--judge-model", "--judge", leaves=JUDGE_MOVED_LEAVES),
    FlagJoin("--extract-provider", "--extract-model", "--extract-model", leaves=(
        ("catalog", "novelty"), ("content", "novelty", "analyze"), ("content", "novelty", "probe"),
    )),
)


# Leaves that take `--out-dir`; `--output-dir` moves to it on each.
OUT_DIR_LEAVES: tuple[tuple[str, ...], ...] = (
    ("agent", "run"), ("arms", "matrix-run"), ("arms", "run"), ("benchmark", "batch"), ("benchmark", "preflight"),
    ("benchmark", "run"), ("catalog", "eval"), ("catalog", "novelty"), ("dashboard", "generate"),
    ("data", "export"), ("data", "import", "docling"), ("eval", "check"), ("eval", "tasks", "generate"),
    ("evaluate",), ("explore", "run"), ("repo", "reach"), ("repo", "run"), ("repo", "skill-reach"),
    ("content", "novelty", "analyze"), ("content", "novelty", "join"), ("content", "novelty", "retest"),
    ("skill", "pilot"), ("subjects", "run"), ("tasks", "run"),
)

# Leaves where `--out` names a directory (it moves to `--out-dir` below); `--out` is a file on every other leaf.
OUT_AS_DIR_LEAVES: tuple[tuple[str, ...], ...] = (
    ("repo", "run"), ("repo", "reach"), ("repo", "skill-reach"), ("eval", "check"), ("eval", "tasks", "generate"),
)

# Leaves that take `--out` as a file, the JSON artifact's file: `--out-json` moves to it on each of these.
OUT_FILE_LEAVES: tuple[tuple[str, ...], ...] = (
    ("agent", "replay"), ("answers", "generate"), ("arms", "matrix-run"), ("arms", "plugin-delta"), ("arms", "run"),
    ("catalog", "repair-receipt"), ("catalog", "routing"), ("catalog", "routing-compare"),
    ("catalog", "trigger-probe"), ("delivery", "release"), ("delivery", "scan"), ("docs", "check"),
    ("docs", "compare"), ("eval", "coverage"), ("eval", "graph"), ("eval", "headroom"), ("eval", "import"),
    ("eval", "inspect"), ("eval", "judge", "agreement"), ("eval", "judge", "validate"), ("eval", "judge", "wording"),
    ("eval", "leak"), ("eval", "personas", "discover"), ("eval", "questions", "analyze"),
    ("eval", "questions", "generate"), ("eval", "questions", "refine"), ("eval", "questions", "review"),
    ("eval", "redteam"), ("eval", "score", "checklist"), ("eval", "score", "grounding"),
    ("eval", "score", "pairwise"), ("eval", "score", "panel"), ("eval", "score", "pointwise"),
    ("eval", "score", "reference"), ("eval", "skill-coverage"), ("eval", "triggers", "generate"), ("explore", "run"),
    ("repo", "budget"), ("repo", "hits", "sheet"), ("repo", "inspect"), ("repo", "scan"), ("repo", "security"),
    ("report", "eval"), ("report", "generate"), ("report", "model-compare"), ("report", "opportunities"),
    ("report", "summary"), ("content", "novelty", "analyze"), ("content", "novelty", "atoms"),
    ("content", "novelty", "ground"), ("content", "novelty", "items"), ("content", "novelty", "probe"),
    ("content", "novelty", "view"), ("skill", "routing"), ("skill", "sensitivity"), ("content", "shorten"),
    ("subjects", "evidence"), ("subjects", "run"), ("tasks", "run"), ("tools", "preference"),
)


FLAG_MOVES: tuple[FlagMove, ...] = (
    # Output concept (F1b): directories use `--out-dir` and JSON artifacts use `--out`.
    FlagMove("--output-dir", "--out-dir", leaves=OUT_DIR_LEAVES),
    FlagMove("--out-json", "--out", leaves=OUT_FILE_LEAVES),
    # the file every `--output` leaf writes, as `--out` (`-o` stays); other leaves keep their argparse error
    FlagMove("--output", "--out", leaves=(
        ("answers", "generate"), ("eval", "import"), ("eval", "judge", "agreement"), ("eval", "judge", "validate"),
        ("eval", "judge", "wording"), ("eval", "personas", "discover"), ("eval", "questions", "analyze"),
        ("eval", "questions", "generate"), ("eval", "questions", "refine"), ("eval", "questions", "review"),
        ("eval", "score", "checklist"), ("eval", "score", "grounding"), ("eval", "score", "pairwise"),
        ("eval", "score", "panel"), ("eval", "score", "pointwise"), ("eval", "score", "reference"),
        ("report", "generate"),
    )),
    # The view file of `content novelty analyze` is a render format, as `content novelty view --format` is.
    FlagMove("--view-format", "--format", leaves=(("content", "novelty", "analyze"),)),
    # `--out` names a file everywhere else, so the directory leaves move on their own.
    FlagMove("--out", "--out-dir", leaves=OUT_AS_DIR_LEAVES),
    # Tokens concept (F1b): `--max-tokens` maps to retrieval or output based on the leaf.
    FlagMove("--max-tokens", "--retrieval-tokens", leaves=(
        ("answers", "generate"), ("benchmark", "run"), ("benchmark", "preflight"), ("benchmark", "batch"),
    )),
    FlagMove("--max-tokens", "--max-output-tokens", leaves=(
        ("memory", "dream"),
        ("arms", "run"), ("arms", "matrix-run"), ("subjects", "run"), ("tools", "preference"),
        ("content", "novelty", "analyze"), ("content", "novelty", "atoms"),
        ("content", "novelty", "probe"), ("skill", "pilot"), ("skill", "propose"), ("content", "shorten"),
        ("skill", "routing"), ("skill", "sensitivity"), ("catalog", "routing"), ("catalog", "novelty"),
    )),
    FlagMove("--budgets", "--token-budgets", leaves=(
        ("content", "novelty", "analyze"), ("content", "novelty", "atoms"),
        ("content", "novelty", "probe"), ("content", "shorten"), ("catalog", "novelty"),
    )),
    # Reps concept (F1b): each old spelling counted the same thing on its one leaf, so the move
    # is limited to that leaf (elsewhere the hint would name a flag the command does not take).
    FlagMove("--repeats", "--reps", leaves=(("tasks", "run"),)),
    FlagMove("--work-repeats", "--reps", leaves=(("subjects", "run"),)),
    FlagMove("--multi-run", "--reps", leaves=(("benchmark", "run"),)),
    FlagMove("--trials", "--reps", leaves=(("catalog", "trigger-probe"),)),
    # Concurrency concept (F1b): how much runs at once; `-j` stays as its short form. The old
    # `--jobs` was on these three leaves only.
    FlagMove("--jobs", "--concurrency", leaves=(("catalog", "check"), ("eval", "check"), ("repo", "run"))),
    # Inputs concept (F1b): a questions JSON file is `--questions FILE`. `evaluate` only: the other
    # spellings of a questions file are not this one (`--questions-from` also takes a run directory).
    FlagMove("--custom-questions", "--questions", leaves=(("evaluate",),)),
    # Fail-on concept (F1b): a gate on warnings or failures is `--fail-on {warn,fail}`. The moved
    # leaves gate on the level their old flag gated on; `--strict` keeps its other meanings.
    FlagMove("--fail-on-warning", "--fail-on=warn", leaves=(("eval", "check"), ("repo", "budget"))),
    FlagMove("--fail-on-error", "--fail-on=fail", leaves=(("repo", "inspect"),)),
    FlagMove("--strict", "--fail-on=warn", leaves=(("eval", "triggers", "generate"),)),
    # Run-name concept (F1b): the identity of a run directory. `--batch` is the batch directory's name on repo run.
    FlagMove("--run-id", "--name", leaves=(("answers", "generate"), ("eval", "score", "pointwise"), ("report", "eval"))),
    FlagMove("--batch", "--name", leaves=(("repo", "run"),)),
    # Force concept (F1b): re-run over existing output. benchmark run and batch discard the cached personas and questions.
    FlagMove("--force-regen", "--force", leaves=(("benchmark", "run"), ("benchmark", "batch"))),
    # Policy concept (F1b): the statistics of a comparison; `--correction` takes holm or bh.
    FlagMove("--stats-correction", "--correction", leaves=(
        ("arms", "run"), ("arms", "matrix-run"), ("report", "model-compare"),
    )),
    # Spend concept (F1b): a whole-command cap is --max-usd, a cap per agent run is --max-usd-per-cell.
    FlagMove("--max-cost-usd", "--max-usd", leaves=(("tools", "preference"),)),
    FlagMove("--max-batch-usd", "--max-usd", leaves=(("repo", "run"),)),
    FlagMove("--budget", "--max-usd-per-cell", leaves=(
        ("repo", "run"), ("repo", "reach"), ("repo", "skill-reach"),
    )),
    # Model concept (F1b): a bare judge model moves to `--judge` (the provider is in the value).
    FlagMove("--judge-model", "--judge", leaves=JUDGE_MOVED_LEAVES),
    FlagMove("--judges", "--judge", leaves=(("eval", "judge", "agreement"),), split=","),
    # Dry-run concept (F1b): estimate, make no paid call. `subjects run --work-dry-run` is not moved:
    # it gates only executable-task agents, so it has no matching canonical meaning (see the allowlist).
    FlagMove("--estimate-only", "--dry-run", leaves=(
        ("catalog", "routing"), ("skill", "routing"), ("content", "novelty", "analyze"),
    )),
    # Timeout concept (F1b): the phase is a prefix of the value. A bare SEC on `repo run` stays the agent run.
    FlagMove("--build-timeout", "--timeout", leaves=(("repo", "run"), ("eval", "check")), prefix="build="),
    FlagMove("--grade-timeout", "--timeout", leaves=(("repo", "run"), ("eval", "check")), prefix="verify="),
    # Arm concept (F1b): a subject arm list is repeatable --arm; the old comma list is the same value.
    FlagMove("--arms", "--arm", leaves=(("arms", "run"), ("arms", "matrix-run"), ("explore", "run"))),
    # Harness concept (F1b): the list of harnesses a tasks run uses, repeatable or comma-separated.
    FlagMove("--harnesses", "--harness", leaves=(("tasks", "run"),)),
    # Baseline concept (F1b): the artifact or snapshot a comparison is made against.
    FlagMove("--baseline-json", "--baseline", leaves=(("arms", "plugin-delta"),)),
    FlagMove("--base", "--baseline", leaves=(("docs", "compare"),)),
)

RETIRED_FLAGS: tuple[RetiredFlag, ...] = (
    RetiredFlag(
        "--top-k",
        "--top-k was removed from `eval questions generate`: the seed topics are extracted from the doc source "
        "without a breadth, so the flag changed nothing there. Drop it; `retrieval.top_k` of the config still "
        "sets the breadth of the commands that retrieve docs",
        leaves=(("eval", "questions", "generate"),),
    ),
)


RETIRED_VALIDATE_OPTIONS: tuple[str, ...] = (
    "--manifest", "--manifest-file", "--cache-dir", "--out", "--json", "--fail-on", "--help",
)
RETIRED_VALIDATE_VALUE_OPTIONS: frozenset[str] = frozenset({"--manifest", "--manifest-file", "--cache-dir", "--out", "--fail-on"})


def retired_reason(tokens: Iterable[str], leaf: tuple[str, ...]) -> str | None:
    """Why a flag in ``tokens`` (the argv after the leaf's name) is retired on ``leaf``, or None when none is."""
    for token in tokens:
        if token == "--":  # the end of options: what follows is positional
            return None
        name = token.partition("=")[0]
        for retired in RETIRED_FLAGS:
            if name == retired.old and leaf in retired.leaves:
                return retired.why
    return None



# `repo reach`, `repo skill-reach` and `repo run` --carry-login (dokimi/repos/login_carry.py)
CARRY_LOGIN_HELP = ("Let the harness use your own sign-in and nothing else of yours: copy only the Codex login file "
                    "(auth.json) into the run's fresh CODEX_HOME, or forward CLAUDE_CODE_OAUTH_TOKEN to Claude Code. "
                    "Settings, skills and memory stay out; the output's harness.isolation records it. Default: isolated")
