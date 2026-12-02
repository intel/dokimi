# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Helpers the command modules share, public so no module imports another's private name.

Each one moved here from the module that defined it, unchanged except for its name. A name
used only by its own module stays there.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dokimi import cli_flags
from dokimi.cli_model_ref import add_model_flag
from dokimi.cli_types import unit_interval
from dokimi.commands._output import save_artifact_or_exit
from dokimi.commands.novelty_run import add_judge2_args, add_panel_args, add_spend_cap
from dokimi.defaults import (
    DEFAULT_ANSWER_MODEL,
    DEFAULT_ANSWER_PROVIDER,
    DEFAULT_GENERATOR_MODEL,
    DEFAULT_GENERATOR_PROVIDER,
    DEFAULT_JUDGE_MODEL,
    DEFAULT_JUDGE_PROVIDER,
)
from dokimi.llm import ANSWER_PROVIDERS as PROVIDERS
from dokimi.repos.l0.config import new_failures
from dokimi.utils import InputError

if TYPE_CHECKING:
    from dokimi.novelty.tiers import RunSettings
    from dokimi.repos import RepoSource


def settings_from_args(args: argparse.Namespace) -> RunSettings:
    """The run settings these flags resolve to; a flag the command lacks is unset."""
    from dokimi.novelty.tiers import FLAG_DEFAULTS, resolve_settings

    return resolve_settings(getattr(args, "tier", None), {
        flag: getattr(args, flag, default) for flag, default in FLAG_DEFAULTS.items()})


def arms_from_spec(spec: str) -> tuple[str, ...]:
    from dokimi.novelty.measure import parse_arms

    try:
        return parse_arms(spec)
    except ValueError as exc:
        raise InputError(str(exc)) from exc


def bundle_from_args(args: argparse.Namespace):
    """Resolve `--artifact` to a bundle, with the note that keeps a cheap run honest."""
    from dokimi.novelty.bundle import load_bundle

    try:
        artifact_bundle = load_bundle(
            args.artifact,
            include_resources=args.include_resources,
            roles=tuple(args.resource_roles) if args.resource_roles else None,
            max_file_words=args.max_file_words,
            max_total_words=args.max_resource_words,
        )
    except (OSError, ValueError, RecursionError) as exc:
        raise InputError(f"cannot load --artifact {args.artifact}: {exc}") from exc
    note = artifact_bundle.coverage_note()
    if note:
        print(f"NOTE: {note}", file=sys.stderr)
    return artifact_bundle


def add_bundle_args(parser: argparse.ArgumentParser, positive_int) -> None:
    """Flags that decide *which files of the artifact* are measured.

    On `atoms` as well as `analyze`: the cheap path is `skill novelty atoms` once and
    `skill novelty probe --atoms` per model, so the bundle decision has to be makeable at
    extraction time or the reuse path can only ever see the entry point.
    """
    parser.add_argument("--include-resources", action="store_true", dest="include_resources",
                        help="Measure the whole skill bundle, not just SKILL.md. In the "
                             "33-skill study corpus 0.72 of all words live in bundled "
                             "references/scripts/patterns (worst skill: 0.99), so an "
                             "entry-point-only run says little about a progressive-disclosure "
                             "skill. Costs proportionally more: the bill is ~4 LLM calls per "
                             "paired probe")
    parser.add_argument("--resource-roles", nargs="+", default=None, dest="resource_roles",
                        choices=["reference", "pattern", "eval", "script", "template",
                                 "trigger", "data", "top", "other"],
                        help="Restrict bundled files to these roles (default: every "
                             "role except eval)")
    parser.add_argument("--max-file-words", type=positive_int, default=4000,
                        dest="max_file_words",
                        help="Skip a bundled file larger than this instead of truncating it; a "
                             "cut reference would be attributed as if complete")
    parser.add_argument("--max-resource-words", type=positive_int, default=20000,
                        dest="max_resource_words",
                        help="Total budget across bundled files, taken in role order "
                             "(reference, pattern, eval, rest) and recorded per exclusion")


def add_common_args(parser: argparse.ArgumentParser, positive_int) -> None:
    parser.add_argument("--artifact", required=True,
                        help="skill:<path to SKILL.md or its directory>, or text:<path>")
    parser.add_argument("--max-atoms", type=positive_int, default=None, dest="max_atoms",
                        help="Atom cap per artifact (default 120). The measurement is "
                             "LLM-call bound: atoms × probes × arms × (answer + grade). "
                             "Unset by default so that passing the default value explicitly "
                             "still overrides a --tier cap")
    parser.add_argument("--all-atoms", action="store_true", dest="all_atoms",
                        help="Probe every extracted atom (opt-in: the expensive sweep); with "
                             "--atoms, every atom in the file, not only the cap's sample")
    cli_flags.add(parser, "tokens", "--token-budgets", metavar="F", type=unit_interval, nargs="+", default=[0.75, 0.5],
                  dest="budgets", help="Target token fractions for shortening candidates")
    parser.add_argument("--seed", type=int, default=0,
                        help="Seed for the shuffled control and random selection, so both "
                             "are reproducible across runs")


def add_extractor_arg(parser: argparse.ArgumentParser, help: str) -> None:
    add_model_flag(
        parser, "--extract-model", dest="extract_model", provider_dest="extract_provider",
        providers=PROVIDERS, default_model=None, default_provider=None, help=help,
    )


def add_cache_dir_arg(parser: argparse.ArgumentParser, *, reruns_pay_for: str) -> None:
    """The retention memo: read by the commands that adjudicate retention (analyze, shorten)."""
    parser.add_argument("--cache-dir", default=None, dest="cache_dir",
                        help="Disk memo of the retention adjudications only, not the model replies: "
                             "a rerun with the same directory replays them at $0. The response cache "
                             "for replies is separate and opt-in (set DOKIMI_RESPONSE_CACHE to a "
                             f"writable directory); without it a rerun pays again for {reruns_pay_for}.")


def add_model_args(parser: argparse.ArgumentParser, positive_int) -> None:
    add_model_flag(
        parser, "--model", dest="model", provider_dest="provider",
        providers=PROVIDERS, default_model=DEFAULT_ANSWER_MODEL, default_provider=DEFAULT_ANSWER_PROVIDER,
        help="The model under measurement — novelty is a property of the "
                             "(artifact, model) pair, not of the file",
    )
    parser.add_argument("--judge-model", default=None, dest="judge_model",
                        help="Grading model; must differ from --model (default: "
                             f"{DEFAULT_JUDGE_PROVIDER}/{DEFAULT_JUDGE_MODEL}, or "
                             f"{DEFAULT_GENERATOR_PROVIDER}/{DEFAULT_GENERATOR_MODEL} when "
                             "--model is that judge). A --judge-model without "
                             "--judge-provider runs on the provider from --model")
    parser.add_argument("--judge-provider", default=None, dest="judge_provider", choices=PROVIDERS,
                        help="Provider for the judge. Without --judge-model, the default judge "
                             "that runs on this provider; if none does, the run exits asking "
                             "for --judge-model")
    add_panel_args(parser)
    add_extractor_arg(parser, "Extractor/adjudicator model (defaults to --judge-model, "
                              "so the answering model never writes its own answer key)")
    cli_flags.add(parser, "tokens", "--max-output-tokens", metavar="N", type=positive_int, default=None,
                  dest="max_tokens", help="Output-token ceiling. Raise for reasoning models, which can "
                  "spend the provider default on reasoning and return empty text")
    parser.add_argument("--arms", default="no_artifact,full",
                        help="Arms to run: no_artifact,full[,placebo][,shuffled]"
                             "[,no_artifact_repeat] (the last is the noise floor)")
    parser.add_argument("--context-framing", default="reference", dest="context_framing",
                        choices=("reference", "neutral"),
                        help="How the context is introduced: as reference material, or as a "
                             "document that may be irrelevant (the placebo framing control)")
    parser.add_argument("--placebo-text", default=None, dest="placebo_text",
                        help="File of domain-mismatched text for the placebo control: it "
                             "separates 'this artifact carries knowledge' from 'this model "
                             "reacts to any long context'")
    parser.add_argument("--concurrency", type=positive_int, default=5)
    parser.add_argument("--allow-self-judge", action="store_true", dest="allow_self_judge",
                        help="Let the answering model grade itself (inflates scores), or --judge2 be"
                             " the first judge's model (its agreement is not independent)")
    add_judge2_args(parser, PROVIDERS)
    parser.add_argument("--no-paraphrase", action="store_true", dest="no_paraphrase")
    parser.add_argument("--no-reversal", action="store_true", dest="no_reversal")
    add_spend_cap(parser)


def require_ragas() -> None:
    """Exit before any model call when the ragas extra is not installed."""
    if importlib.util.find_spec("ragas") is None:
        sys.exit("RAGAS meta-evaluation needs the ragas extra: pip install 'dokimi[ragas]'")


def run_ragas_eval(answers, output_path, args) -> None:
    """Run RAGAS meta-evaluation and save results alongside answers."""
    from dokimi.eval.question_text import EmptyQuestionError
    from dokimi.eval.ragas_eval import RagasEvaluator

    ragas_model = getattr(args, "ragas_model", DEFAULT_JUDGE_MODEL)
    ragas_provider = getattr(args, "ragas_provider", DEFAULT_JUDGE_PROVIDER)

    print(f"\n🔍 Running RAGAS meta-evaluation ({ragas_provider}/{ragas_model})...")
    try:
        evaluator = RagasEvaluator(
            llm_model=ragas_model,
            provider=ragas_provider,
        )
        result = evaluator.evaluate(answers, include_without_docs=True)

        # Save ragas results alongside answers
        ragas_path = output_path.with_name(output_path.stem + "_ragas.json")
        payload = {**result.to_dict(), "ragas_model": f"{ragas_provider}/{ragas_model}"}
        save_artifact_or_exit("ragas", payload, ragas_path, code=2)

        print(result.format_summary())
        print(f"✅ Saved RAGAS results to {ragas_path}")

    except EmptyQuestionError:
        raise  # a bad input record is a refusal, not a RAGAS failure: cli.main reports it (exit 2)
    except ImportError as exc:
        sys.exit(f"RAGAS meta-evaluation was requested but cannot run: {exc}")
    except Exception as exc:  # noqa: BLE001 - RAGAS is an optional extra pass; its failure is printed
        print(f"\n⚠️  RAGAS evaluation failed: {exc}")


def judge_ref(text: str) -> tuple[str, str]:
    """``PROVIDER/MODEL`` as ``(provider, model)``; the model may hold more slashes (``openrouter/a/b``)."""
    from dokimi.llm import ANSWER_PROVIDERS, PROVIDER_ALIASES

    provider, sep, model = text.partition("/")
    known = (*ANSWER_PROVIDERS, *PROVIDER_ALIASES)
    if not sep or not model.strip() or provider not in known:
        raise argparse.ArgumentTypeError(f"takes PROVIDER/MODEL, PROVIDER one of {', '.join(known)}; got {text!r}")
    return provider, model


def print_scan_text(manifest, payload: dict, out: str | None) -> None:
    """The text report of ``repo scan``: the counts, the warnings, the typecheck and static lines, the FAIL lines."""
    c = payload["counts"]
    detected = " (detected)" if payload["adapters_detected"] else ""
    print(f"{manifest.id}: {len(payload['files'])} guidance files in {payload['repo']['tree']}; "
          f"adapters: {', '.join(payload['adapters']) or 'none'}{detected}")
    ignored = f" ({c['ignored']} ignored)" if c.get("ignored") else ""
    print(f"  claims: {c['total']} (ok {c['ok']}, unresolved {c['unresolved']}{ignored}, fail {c['fail']})")
    for warning in payload["warnings"]:
        print(f"  warning: {warning}")
    if payload["incomplete"]:
        print(f"  incomplete: {'; '.join(payload['incomplete_reasons'])} (repo scan --fail-on fail exits 1)")
    tc = payload["typecheck"]
    if tc is not None:
        where = tc["python"] or "no --python-env: unknown"
        print(f"  typecheck {tc['tool']} {tc['tool_version'] or ''} ({where}): {tc['fences']} python fences, "
              f"{tc['checked']} checked, {tc['fail']} fail, {tc['unknown']} unknown, {tc['syntax']} not Python")
    static_info = payload["static"]
    if static_info is not None and not static_info["errors"]:
        r = payload["by_source"]["repository"]
        print(f"  repository static: {r['total']} claims, {r['fail']} fail; "
              f"{static_info['superseded']} framework claims replaced")
    base = payload.get("baseline")
    if base:
        print(f"  baseline {base['source']}: {base['new']} new fail, {base['known']} known, {base['fixed']} fixed")
    for claim in payload["claims"]:
        if claim["status"].split("_", 1)[0] == "fail":
            mark = "known" if claim.get("baselined") else "FAIL"
            print(f"  {mark} {claim['file']}:{claim['line']} [{claim.get('kind')}] "
                  f"{str(claim.get('claim'))[:90]} -- {claim.get('why')}")
    if out:
        print(f"wrote {out}")


def scan_gate(payload: dict, gate: bool) -> None:
    """--fail-on fail: exit 1 on a failed claim or an incomplete scan, saying on stderr what the scan missed."""
    if not gate or not (new_failures(payload) or payload["incomplete"]):
        return
    if payload["incomplete"]:
        print(f"✗ scan incomplete: {'; '.join(payload['incomplete_reasons'])}", file=sys.stderr)
    sys.exit(1)


def scan_reason(payload: dict, static_errors: list, gate: bool) -> str:
    """Why a --json scan failed: every cause the gate tripped on, joined by ``; `` (a scan can fail on more than
    one). The --static problems always fail the run; the failed claims and the incomplete scan only under
    --fail-on fail."""
    parts = []
    if static_errors:
        parts.append(f"{len(static_errors)} --static problem(s) not merged")
    if gate and new_failures(payload):
        known = (payload.get("baseline") or {}).get("known")
        parts.append(f"{new_failures(payload)} claim(s) failed" + (f" ({known} more known in the baseline)" if known else ""))
    if gate and payload["incomplete"]:
        reasons = "; ".join(payload.get("incomplete_reasons") or [])
        parts.append(f"scan incomplete: {reasons}" if reasons else "scan incomplete")
    return "; ".join(parts)


def typecheck_or_exit(args: argparse.Namespace):
    """The ``--typecheck`` check, or None; ``--python-env`` needs it and must name an interpreter."""
    from dokimi.repos.l0 import Check

    if not args.typecheck:
        if args.python_env is not None:
            raise InputError("--python-env needs --typecheck")
        if args.typecheck_tool is not None:
            raise InputError("--typecheck-tool needs --typecheck")
        return None
    tool = args.typecheck_tool or "mypy"
    # a directory is X_OK too: only a regular file can be the interpreter
    if args.python_env is not None and not (os.path.isfile(args.python_env) and os.access(args.python_env, os.X_OK)):
        raise InputError(f"--python-env {args.python_env}: not an executable interpreter")
    if tool != "mypy" and shutil.which(tool) is None:
        raise InputError(f"--typecheck-tool {tool}: not on PATH")
    python = os.path.abspath(args.python_env) if args.python_env is not None else None  # the tool runs elsewhere
    return Check(tool, python)


def cache_dir_from_args(args: argparse.Namespace) -> Path | None:
    """``--cache-dir`` as given, or ``None``; a value no clone can be cached in is a usage error (2) (#765).

    Without the flag, a non-empty ``$DOKIMI_REPO_CACHE`` is checked and returned the same way (#827); the flag wins.
    A read-only directory passes: a populated one replays without writing; an empty one fails later with exit 1.
    """
    import os

    from dokimi.commands.cache_dir import CLONE_USE, resolved_cache_dir

    env = os.environ.get("DOKIMI_REPO_CACHE")
    if not args.cache_dir and env:
        return resolved_cache_dir(env, CLONE_USE, label="$DOKIMI_REPO_CACHE")
    return resolved_cache_dir(args.cache_dir, CLONE_USE, label="--cache-dir")


def parse_source(args: argparse.Namespace) -> RepoSource:
    """The source as typed: a malformed string, an unpinned remote, a local path that is not a directory or a ``--cache-dir`` that is not a usable directory is a usage error (2); a local path the filesystem refuses to stat (no permission to traverse it) is 1."""
    from dokimi.repos import RepoSource, SourceError

    try:
        source = RepoSource.parse(args.source)
    except SourceError as exc:
        raise InputError(str(exc)) from exc
    except OSError as exc:  # Path.is_dir raises PermissionError on Python 3.11-3.13
        print(f"✗ {exc}", file=sys.stderr)
        sys.exit(1)
    cache_dir_from_args(args)  # a bad --cache-dir is a usage error too, and must not reach a handler of the clone's failures
    return source


def normalize_whitespace(text: str, max_len: int | None = 100) -> str:
    """One line: whitespace runs become one space, control characters are escaped, then truncated."""
    flat = re.sub(r"\s+", " ", text).strip()
    printable = "".join(c if c.isprintable() else c.encode("unicode_escape").decode("ascii") for c in flat)
    return printable[:max_len]


def code_index_for(path: str | None) -> Any:
    """The SCIP index at ``path`` (``None`` without one); exit 2 when it cannot be read."""
    if path is None:
        return None
    from dokimi.repos.code_index import load
    from dokimi.repos.errors import CodeIndexError

    try:
        return load(path)
    except (OSError, CodeIndexError) as exc:
        raise InputError(f"cannot read the code index {path}: {exc}") from exc


def run_errors():
    from dokimi.repos import ManifestError, SourceError
    from dokimi.repos.container import ContainerError
    from dokimi.repos.harness_profile import ProfileError
    from dokimi.repos.arms import ArmError
    from dokimi.repos.workspace import PrepError

    return (ArmError, SourceError, ManifestError, ContainerError, PrepError, ProfileError, ValueError, OSError)


def pairwise_judges(args: argparse.Namespace) -> list[tuple[str, str]]:
    """``(model, provider)`` of the pairwise judge, then of the escalation judge when one is named."""
    judges = [(args.judge_model, args.judge_provider)]
    if getattr(args, "escalate_model", None):
        judges.append((args.escalate_model, args.escalate_provider or args.judge_provider))
    return judges


def load_runtime_config() -> dict:
    import yaml

    from dokimi.config import runtime_config_path

    config_path = runtime_config_path()
    if not config_path.exists():
        return {}
    try:
        loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise InputError(f"cannot read {config_path}: {exc}") from exc
    except (yaml.YAMLError, ValueError, RecursionError) as exc:  # ValueError: a bad date; RecursionError: deep nesting
        raise InputError(f"invalid YAML in {config_path}: {exc}") from exc
    if loaded is not None and not isinstance(loaded, dict):
        raise InputError(f"expected a mapping in {config_path}")
    config = loaded or {}
    for key in ("products", "retrieval"):
        if config.get(key) is not None and not isinstance(config[key], dict):
            raise InputError(f"'{key}' in {config_path} must be a mapping")
    return config
