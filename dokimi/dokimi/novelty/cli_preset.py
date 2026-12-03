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
from dokimi.utils import InputError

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


def codex_signed_in(runner=None) -> bool:
    """Whether ``codex login status`` reports a sign-in. Runs no model; a missing CLI is ``False``."""
    from dokimi import llm_cli

    return llm_cli.detect("codex-cli", runner).authenticated is True


def codex_default_model(env=None) -> str | None:
    """The ``model`` the user set in Codex's own ``config.toml`` (under ``$CODEX_HOME``, else ``~/.codex``).

    ``codex exec`` runs with ``--ignore-user-config`` and always gets ``--model``, so the judge
    takes the model the user chose for Codex, not one dokimi names. ``None`` when none is set.
    """
    env = os.environ if env is None else env
    home = Path(env.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        model = tomllib.loads((home / "config.toml").read_text(encoding="utf-8")).get("model")
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
    return model.strip() if isinstance(model, str) and model.strip() else None


def remaining_warnings(answerer: tuple[str, str], extractor: tuple[str, str],
                       judge: tuple[str, str]) -> tuple[str, ...]:
    """The validity warnings the roles still raise, each with its reason."""
    from dokimi.novelty.provenance import vendor_of
    from dokimi.utils import same_model

    out = []
    if same_model(extractor[1], judge[1]):
        out.append(f"the extractor and the judge are one model ({judge[1]}): it grades against the answer key it wrote")
    elif vendor_of(extractor[1]) == vendor_of(judge[1]):
        out.append(f"the extractor ({extractor[1]}) and the judge ({judge[1]}) are one vendor: the judge may "
                   "favour an answer key its own vendor wrote")
    if vendor_of(answerer[1]) == vendor_of(judge[1]):
        out.append(f"the answerer ({answerer[1]}) and the judge ({judge[1]}) are one vendor: a judge can favour "
                   "answers of its own vendor")
    return tuple(out)


def resolve(name: str, runner=None, env=None) -> Preset:
    """The roles of preset *name*; the judge moves to Codex when its CLI is signed in and names a model."""
    if name != "claude":
        raise InputError(f"--cli-preset {name!r}: choose one of {', '.join(PRESETS)}")
    answerer, extractor = (_CLAUDE, "haiku"), (_CLAUDE, "opus")
    signed_in = codex_signed_in(runner)
    codex_model = codex_default_model(env) if signed_in else None
    judge = (_CODEX, codex_model) if codex_model else (_CLAUDE, "sonnet")
    remaining = remaining_warnings(answerer, extractor, judge)
    if not signed_in:
        remaining += ("the Codex CLI is not signed in (codex login status), so no judge of another vendor "
                      "is reachable; sign in with `codex login` for one",)
    elif not codex_model:
        remaining += ("the Codex CLI is signed in but its config.toml sets no `model`, so the judge stays on "
                      "claude-cli; set `model` there for a judge of another vendor",)
    return Preset(answerer, extractor, judge, bool(codex_model), remaining)


_CONFLICTS = (("judge_model", "--judge-model"), ("judge_provider", "--judge-provider"),
              ("judges", "--judge"), ("extract_model", "--extract-model"),
              ("extract_provider", "--extract-model"))


def apply(args: argparse.Namespace, runner=None) -> Preset | None:
    """Set the role flags of *args* from ``--cli-preset`` and print the roles and remaining warnings.

    Raises:
        InputError: ``--cli-preset`` with a role flag it sets; one of the two would be ignored.
    """
    name = getattr(args, "cli_preset", None)
    if not name:
        return None
    given = [flag for dest, flag in _CONFLICTS if getattr(args, dest, None)]
    if (args.model, args.provider) != (DEFAULT_ANSWER_MODEL, DEFAULT_ANSWER_PROVIDER):
        given.insert(0, "--model")
    if given:
        raise InputError(f"--cli-preset sets every role; leave out {', '.join(dict.fromkeys(given))}")
    preset = resolve(name, runner)
    args.provider, args.model = preset.answerer
    args.extract_provider, args.extract_model = preset.extractor
    args.judge_provider, args.judge_model = preset.judge
    roles = ", ".join(f"{role} {p}/{m}" for role, (p, m) in
                      (("answerer", preset.answerer), ("extractor", preset.extractor), ("judge", preset.judge)))
    print(f"--cli-preset {name}: {roles}", file=sys.stderr)
    if preset.remaining:
        print("Validity warnings that remain:", file=sys.stderr)
        for line in preset.remaining:
            print(f"  - {line}", file=sys.stderr)
    else:
        print("Validity warnings that remain: none", file=sys.stderr)
    return preset
