# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``--cli-preset``: one flag that sets the three novelty roles for a run on signed-in CLIs.

On ``claude-cli`` only Claude models are reachable, so a plain run picks the extractor and the
judge from one family and the user needs six provider/model flags to separate them at all.
The ``claude`` preset gives each role its own model (answerer ``haiku``, extractor ``opus``,
judge ``sonnet``) and, when ``codex login status`` says the Codex CLI is signed in, moves the
judge to Codex so it is of another vendor than both the answerer and the answer key. The check
calls no model. The preset then names each validity warning that remains, and why.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass

import os
import tomllib
from pathlib import Path

from dokimi.defaults import DEFAULT_ANSWER_MODEL, DEFAULT_ANSWER_PROVIDER
from dokimi.files import InputError

#: The presets ``--cli-preset`` takes.
PRESETS = ("claude",)
_CLAUDE = "claude-cli"
_CODEX = "codex-cli"


@dataclass(frozen=True)
class Preset:
    """The (provider, model) of each role, and the warnings that remain with them."""

    answerer: tuple[str, str]
    extractor: tuple[str, str]
    judge: tuple[str, str]
    cross_vendor_judge: bool
    remaining: tuple[str, ...]
    notes: tuple[str, ...] = ()  # the part of ``remaining`` about Codex, not about the roles


def codex_signed_in(runner=None) -> bool:
    """Whether ``codex login status`` reports a sign-in. Runs no model; a missing CLI is ``False``."""
    from dokimi import llm_cli

    return llm_cli.detect("codex-cli", runner).authenticated is True


def codex_config(env=None) -> tuple[str | None, str]:
    """The ``model`` of Codex's own ``config.toml`` (under ``$CODEX_HOME``, else ``~/.codex``), and why none is used.

    ``codex exec`` runs with ``--ignore-user-config`` and always gets ``--model``, so the judge
    takes the model the user chose for Codex, not one dokimi names. That model is usable only
    when the default backend serves it: a ``model_provider`` other than ``openai`` or a ``profile``
    sets what ``--ignore-user-config`` drops, so then the model is ``None`` and the reason says so.
    """
    env = os.environ if env is None else env
    home = Path(env.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        config = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None, "its config.toml sets no `model`"
    model = config.get("model")
    if not (isinstance(model, str) and model.strip()):
        return None, "its config.toml sets no `model`"
    if config.get("profile"):
        return None, "its config.toml selects a `profile`, which codex exec ignores with --ignore-user-config"
    if config.get("model_provider") not in (None, "openai"):
        return None, (f"its config.toml sets `model_provider = {config['model_provider']!r}`, which codex exec "
                      "ignores with --ignore-user-config")
    return model.strip(), ""


def codex_default_model(env=None) -> str | None:
    """The model of :func:`codex_config`, or ``None`` when the judge cannot use one."""
    return codex_config(env)[0]


def _key_warnings(extractor: str, judge: str) -> list[str]:
    """The warning when the model that wrote the answer key and the judge are one model or one vendor."""
    from dokimi.novelty.provenance import UNKNOWN_VENDOR, vendor_of
    from dokimi.model_names import same_model

    if same_model(extractor, judge):
        return [f"the extractor and the judge are one model ({judge}): it grades against the answer key it wrote"]
    if vendor_of(extractor) == vendor_of(judge) != UNKNOWN_VENDOR:
        return [f"the extractor ({extractor}) and the judge ({judge}) are one vendor: the judge may "
                "favour an answer key its own vendor wrote"]
    return []


def _answerer_warnings(answerer: str, judge: str) -> list[str]:
    from dokimi.novelty.provenance import vendor_of

    if vendor_of(answerer) == vendor_of(judge):
        return [f"the answerer ({answerer}) and the judge ({judge}) are one vendor: a judge can favour "
                "answers of its own vendor"]
    return []


def remaining_warnings(answerer: tuple[str, str], extractor: tuple[str, str],
                       judge: tuple[str, str]) -> tuple[str, ...]:
    """The validity warnings the roles still raise, each with its reason."""
    return tuple(_key_warnings(extractor[1], judge[1]) + _answerer_warnings(answerer[1], judge[1]))


def resolve(name: str, runner=None, env=None) -> Preset:
    """The roles of preset *name*; the judge moves to Codex when its CLI is signed in and names a model."""
    if name not in PRESETS:
        raise InputError(f"--cli-preset {name!r}: choose one of {', '.join(PRESETS)}")
    answerer, extractor = (_CLAUDE, "haiku"), (_CLAUDE, "opus")
    signed_in = codex_signed_in(runner)
    codex_model, why_not = codex_config(env) if signed_in else (None, "")
    judge = (_CODEX, codex_model) if codex_model else (_CLAUDE, "sonnet")
    remaining = remaining_warnings(answerer, extractor, judge)
    notes: tuple[str, ...] = ()
    if not signed_in:
        notes = ("the Codex CLI is not signed in (codex login status), so no judge of another vendor "
                 "is reachable; sign in with `codex login` for one",)
    elif not codex_model:
        notes = (f"the Codex CLI is signed in but {why_not}, so the judge stays on "
                 "claude-cli; fix that there for a judge of another vendor",)
    return Preset(answerer, extractor, judge, bool(codex_model), remaining + notes, notes)


_CONFLICTS = (("judge_model", "--judge-model"), ("judge_provider", "--judge-provider"),
              ("judges", "--judge"), ("extract_model", "--extract-model"),
              ("extract_provider", "--extract-model"))


def apply(args: argparse.Namespace, runner=None, *, report: bool = True) -> Preset | None:
    """Set the role flags of *args* from ``--cli-preset`` and print the roles and remaining warnings.

    ``report=False`` leaves the warnings to :func:`report`, for a command whose answer key was
    written before this run (``probe``).

    Raises:
        InputError: ``--cli-preset`` with a role flag it sets, or ``--judge2`` without its own
            provider (it would follow a judge that depends on the machine); one of the two would be ignored.
    """
    name = getattr(args, "cli_preset", None)
    if not name:
        return None
    given = [flag for dest, flag in _CONFLICTS if getattr(args, dest, None)]
    if getattr(args, "model_named", False) or (args.model, args.provider) != (
            DEFAULT_ANSWER_MODEL, DEFAULT_ANSWER_PROVIDER):
        given.insert(0, "--model")
    if given:
        raise InputError(f"--cli-preset sets every role; leave out {', '.join(dict.fromkeys(given))}")
    if getattr(args, "judge2", None) and not getattr(args, "judge2_provider", None):
        raise InputError("--cli-preset with --judge2 needs --judge2-provider: without it the second judge "
                         "follows the preset's judge, which depends on whether Codex is signed in")
    preset = resolve(name, runner)
    args.provider, args.model = preset.answerer
    args.extract_provider, args.extract_model = preset.extractor
    args.judge_provider, args.judge_model = preset.judge
    if report:
        print_report(preset, name)
    return preset


def print_report(preset: Preset, name: str = "claude", *, key_extractor: str | None = None,
                 key_saved: bool = False) -> None:
    """Print the roles and the validity warnings that remain.

    ``key_saved``: the answer key was written before this run (``probe``), by *key_extractor*, or
    by a model the saved atoms do not name when that is ``None``. The extractor warnings then read
    that model, not the preset's extractor, which wrote nothing here.
    """
    from dokimi.model_names import same_model

    remaining = preset.remaining
    extractor = f"{preset.extractor[0]}/{preset.extractor[1]}"
    if key_saved:
        extractor = key_extractor or "not named in the saved atoms"
        own_key = [f"the answerer ({preset.answerer[1]}) wrote the saved answer key: the model under "
                   "measurement is graded against its own key"] if key_extractor and same_model(
            key_extractor, preset.answerer[1]) else []
        remaining = tuple(own_key + (_key_warnings(key_extractor, preset.judge[1]) if key_extractor else [
            "the saved atoms name no extractor, so whether the judge shares its vendor is not checked"])
            + _answerer_warnings(preset.answerer[1], preset.judge[1])) + preset.notes
    print(f"--cli-preset {name}: answerer {preset.answerer[0]}/{preset.answerer[1]}, "
          f"extractor {extractor}, judge {preset.judge[0]}/{preset.judge[1]}", file=sys.stderr)
    if remaining:
        print("Validity warnings that remain:", file=sys.stderr)
        for line in remaining:
            print(f"  - {line}", file=sys.stderr)
    else:
        print("Validity warnings that remain: none", file=sys.stderr)
