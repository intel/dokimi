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

from dokimi.commands._output import save_artifact_or_exit
from dokimi.commands.repo_online import online_lines
from dokimi.defaults import (
    DEFAULT_JUDGE_MODEL,
    DEFAULT_JUDGE_PROVIDER,
    DEFAULT_RETRIEVAL_TOP_K,
)
from dokimi.exit_codes import EXIT_FAILURE, EXIT_USAGE
from dokimi.model_names import direct_model_provider
from dokimi.repos.l0.config import new_failures
from dokimi.repos.l0.settings_note import applied_settings_note, open_settings_note
from dokimi.files import InputError

if TYPE_CHECKING:
    from dokimi.repos import RepoSource


def require_ragas() -> None:
    """Exit before any model call when the ragas extra is not installed."""
    if importlib.util.find_spec("ragas") is None:
        sys.exit("RAGAS meta-evaluation needs the ragas extra: pip install 'dokimi[ragas]'")


def ragas_path(output_path: Path) -> Path:
    """Where :func:`run_ragas_eval` saves the RAGAS result of the answers file ``output_path``: beside it."""
    return output_path.with_name(output_path.stem + "_ragas.json")


def run_ragas_eval(answers, output_path, args) -> None:
    """Run RAGAS meta-evaluation and save results alongside answers."""
    from dokimi.eval.question_text import EmptyQuestionError
    from dokimi.eval.ragas_eval import RagasEvaluator
    from dokimi.records import AskOutcomeError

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
        saved = ragas_path(output_path)
        payload = {**result.to_dict(), "ragas_model": f"{ragas_provider}/{ragas_model}"}
        save_artifact_or_exit("ragas", payload, saved, code=EXIT_USAGE)

        print(result.format_summary())
        print(f"✅ Saved RAGAS results to {saved}")

    except (AskOutcomeError, EmptyQuestionError):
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


def unscanned_note(payload: dict) -> str | None:
    """The one line naming the docs the guidance names and the scan does not read, or None when there are none.

    A doc an ``[[unscanned]]`` entry acknowledges, and one whose ``counts`` give no claim, is left out (#1753)."""
    listed = [item for item in payload.get("referenced_unscanned") or []
              if not item.get("acknowledged") and (item.get("counts") or {}).get("total") != 0]
    if not listed:
        return None
    parts = []
    for item in listed:
        names = item["named_by"]
        more = ", ..." if len(names) > 3 else ""
        parts.append(f"{item['file']} ({', '.join(names[:3])}{more})")
    pronoun = "it" if len(listed) == 1 else "them"
    return f"named by the guidance, not scanned: {', '.join(parts)}; list {pronoun} under guidance.also_scan to check {pronoun}"


def acknowledged_note(scan_config: object) -> str | None:
    """``acknowledged in .github/dokimi/scan.toml, not scanned: CHANGELOG.md, vendor/CLAUDE.md``: the files the
    ``[[unscanned]]`` entries matched (#1753), or None when they matched none."""
    if not isinstance(scan_config, dict):
        return None
    matched = [f for entry in scan_config.get("unscanned") or [] if isinstance(entry, dict) for f in entry.get("matched") or []]
    return f"acknowledged in {scan_config.get('source')}, not scanned: {', '.join(matched)}" if matched else None


def _print_notes(payload: dict) -> None:
    """The lines after the claim counts: the settings applied, the docs the guidance names and the scan does not read,
    the files ``scan.toml`` acknowledges, and the settings that are off."""
    config = payload.get("scan_config")
    for note in (applied_settings_note(config), unscanned_note(payload), acknowledged_note(config),
                 open_settings_note(config)):
        if note:
            print(f"  {note}")


def _print_online(payload: dict) -> None:
    """The lines of a ``--online`` scan: its summary line, then each dead link (none for an offline scan)."""
    for line in online_lines(payload.get("online")):
        print(line)


SHOWN_CHANGED = 20  # the changed claims the text report lines and the summary's findings give; the report has them all


def _baseline_lines(base: dict | None) -> list[str]:
    """The text of the ``baseline`` block: the fail counts, then the claims added, gone and changed (when the block has them)
    and one line per changed claim, the first ``SHOWN_CHANGED`` and ``... and N more``; the added and gone ones are in the report only."""
    if not base:
        return []
    line = f"  baseline {base['source']}: {base['new']} new fail, {base['known']} known, {base['fixed']} fixed"
    line += f", {base['demoted']} demoted" if base.get("demoted") else ""  # held by weaker settings (#2108)
    line += f", {base['no_longer_scanned']} no longer scanned" if base.get("no_longer_scanned") else ""  # in a file the head does not scan (#2224)
    if "n_added" not in base:
        return [line]
    by = ", ".join(f"{pair}: {n}" for pair, n in (base.get("changed_by") or {}).items())
    line += f"; {base['n_added']} added, {base['n_gone']} gone, {base.get('n_changed', 0)} changed" + (f" ({by})" if by else "")
    changed = base.get("changed") or []
    lines = [f"    {c['file']}:{c['line']} {c['kind']} {str(c['claim'])[:90]} {c['old']} -> {c['new']}" for c in changed[:SHOWN_CHANGED]]
    more = [f"    ... and {len(changed) - SHOWN_CHANGED} more (the report has them all)"] if len(changed) > SHOWN_CHANGED else []
    return [line] + lines + more


def _scanned_files_text(payload: dict) -> str:
    """``1 guidance file and 2 also_scan docs``: the files a scan read, split as ``eval check`` counts guidance.
    A report written before ``also_scan_files`` counts every file as guidance."""
    docs = len(payload.get("also_scan_files") or [])
    guidance = len(payload["files"]) - docs
    text = f"{guidance} guidance file{'' if guidance == 1 else 's'}"
    return text + (f" and {docs} also_scan doc{'' if docs == 1 else 's'}" if docs else "")


def print_scan_text(manifest, payload: dict, written: list[str]) -> None:
    """The text report of ``repo scan``: the adapters that are off while the guidance names their commands, the counts,
    the warnings, the typecheck and static lines, the FAIL lines, then a ``wrote`` line for each of ``written``."""
    from dokimi.repos.l0.adapters_off import adapters_off_notes

    c = payload["counts"]
    detected = " (detected)" if payload["adapters_detected"] else ""
    print(f"{manifest.id}: {_scanned_files_text(payload)} in {payload['repo']['tree']}; "
          f"adapters: {', '.join(payload['adapters']) or 'none'}{detected}")
    for note, _ in adapters_off_notes(payload):  # #1750
        print(f"  {note}")
    ignored = f" ({c['ignored']} ignored)" if c.get("ignored") else ""
    by_name = [f"{c[key]} {what}" for key, what in (("basename", "by bare name"), ("suffix", "by suffix"),
                                                     ("comment", "only in a comment")) if c.get(key)]
    unguarded = f" ({', '.join(by_name)})" if by_name else ""
    print(f"  claims: {c['total']} (ok {c['ok']}{unguarded}, unresolved {c['unresolved']}{ignored}, fail {c['fail']})")
    _print_notes(payload)
    for warning in payload["warnings"]:
        print(f"  warning: {warning}")
    if payload["incomplete"]:
        print(f"  incomplete: {'; '.join(payload['incomplete_reasons'])} (repo scan --fail-on fail exits 1)")
    _print_online(payload)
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
    for line in _baseline_lines(payload.get("baseline")):
        print(line)
    for claim in payload["claims"]:
        if claim["status"].split("_", 1)[0] == "fail":
            mark = "known" if claim.get("baselined") else "FAIL"
            print(f"  {mark} {claim['file']}:{claim['line']} [{claim.get('kind')}] "
                  f"{str(claim.get('claim'))[:90]} -- {claim.get('why')}")
    for what in written:
        print(f"wrote {what}")


def scan_gate(payload: dict, gate: bool) -> None:
    """--fail-on fail: exit 1 on a failed claim or an incomplete scan, saying on stderr what the scan missed."""
    if not gate or not (new_failures(payload) or payload["incomplete"]):
        return
    if payload["incomplete"]:
        print(f"✗ scan incomplete: {'; '.join(payload['incomplete_reasons'])}", file=sys.stderr)
    sys.exit(EXIT_FAILURE)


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
        sys.exit(EXIT_FAILURE)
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


def stop_if_priced_plans(plans, *, label: str, args: argparse.Namespace) -> bool:
    """True when a paid leaf stops before any model client is built: a `--dry-run` (exit 0) or a plan over
    `--max-usd` (exit 3). ``plans`` is one ``(model, provider, prompts, sampling_probe)`` per judge or model; the
    estimate is printed either way. Only this frontend module ends the process, so the exit is here."""
    from dokimi.eval.judge_plan import price_plans

    code = price_plans(plans, label=label, dry_run=args.dry_run, max_usd=args.max_usd)
    if code is None:
        return False
    if code:
        sys.exit(code)
    return True


def stop_if_priced(prompts: list[str], *, label: str, args: argparse.Namespace, sampling_probe: bool = False) -> bool:
    """`stop_if_priced_plans` for one judge, named by the leaf's --judge-model and --judge-provider."""
    return stop_if_priced_plans([(args.judge_model, args.judge_provider, prompts, sampling_probe)],
                                label=label, args=args)


def pairwise_judges(args: argparse.Namespace) -> list[tuple[str, str]]:
    """``(model, provider)`` of the pairwise judge, then of the escalation judge when one is named."""
    judges = [(args.judge_model, args.judge_provider)]
    if getattr(args, "escalate_model", None):
        provider = args.escalate_provider or args.judge_provider
        if not args.escalate_provider and not getattr(args, "judge_provider_named", False):
            provider = direct_model_provider(args.escalate_model, provider)
        judges.append((args.escalate_model, provider))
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


def resolve_top_k(flag: int | None) -> int:
    """The docs a command asks the doc source for: ``--top-k``, else the config's ``retrieval.top_k``, else
    ``DEFAULT_RETRIEVAL_TOP_K``. Every command that takes ``--top-k`` resolves it here (#1969)."""
    if flag is not None:
        return flag
    value = (load_runtime_config().get("retrieval") or {}).get("top_k", DEFAULT_RETRIEVAL_TOP_K)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise InputError(f"retrieval.top_k in the config must be a positive integer, got {value!r}")
    return value
