# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The one default-judge rule, shared by every surface that judges.

It lives beside :mod:`dokimi.model_names` (for :func:`same_model`) rather than in
:mod:`dokimi.defaults`, which model_names imports: a defaults module importing model_names would close
an import cycle.
"""

from dokimi.defaults import (
    BEDROCK_MODEL_IDS,
    JUDGE_MODEL_FOR_PROVIDER,
    DEFAULT_GENERATOR_MODEL,
    DEFAULT_GENERATOR_PROVIDER,
    DEFAULT_JUDGE_MODEL,
    DEFAULT_JUDGE_PROVIDER,
)
from dokimi.model_names import UNKNOWN_VENDOR, direct_model_provider, same_model, vendor_of

#: The Claude CLI aliases, in the order a judge is picked from them.
_CLI_ALIASES = ("opus", "sonnet", "haiku")
#: The CLI answerers whose judge is their own CLI by default: only claude-cli has the alias list the judge is picked from.
_FOLLOWS_ANSWERER_CLI = frozenset({"claude-cli"})


class JudgeIsAnswerer(ValueError):
    """The only default judge on the named ``--judge-provider`` is the model under measurement, or of its family."""


def answerers_family(answerer: str | None, model: str) -> bool:
    """Whether *model* is the answerer or of its family (the same vendor), so it cannot judge it."""
    if answerer is None:
        return False
    if same_model(answerer, model):
        return True
    family = vendor_of(answerer)
    return family != UNKNOWN_VENDOR and family == vendor_of(model)


def _claude_cli_judge(answerer: str | None, provider: str) -> tuple[str, str]:
    # The first alias not of the answerer's family. The model is compared, not a bare name:
    # ``myorg/sonnet`` is not the CLI's sonnet.
    for alias in _CLI_ALIASES:
        if answerer is None or not same_model(answerer, alias):
            return alias, provider
    raise ValueError(f"judge provider {provider}: no judge of another family than {answerer}; "
                     "pass --judge-model as well")


def default_judge_conflict(answerer: str | None, judge: str = DEFAULT_JUDGE_MODEL) -> str:
    """Describe the model or vendor conflict that prevents an implicit judge."""
    if answerer is not None and same_model(answerer, judge):
        return f"the default judge is the model under measurement ({answerer})"
    return f"the default judge is of the answerer's family ({vendor_of(answerer)})"


def _default_pair(answerer: str | None, provider: str | None) -> tuple[str, str]:
    pairs = ((DEFAULT_JUDGE_MODEL, DEFAULT_JUDGE_PROVIDER), (DEFAULT_GENERATOR_MODEL, DEFAULT_GENERATOR_PROVIDER))
    candidates = [(m, p) for m, p in pairs if not answerers_family(answerer, m)]

    def runs_there(model: str, model_provider: str) -> bool:
        return model_provider == provider or (provider == "amazon-bedrock" and model in BEDROCK_MODEL_IDS)

    if provider is None:
        if not candidates:
            raise JudgeIsAnswerer(f"every default judge is of the answerer's family ({answerer}); "
                                  "pass --judge-model as well")
        return candidates[0]
    for m, p in candidates:
        if runs_there(m, p):
            return m, provider
    if any(runs_there(m, p) for m, p in pairs):
        raise JudgeIsAnswerer(f"--judge-provider {provider}: {default_judge_conflict(answerer)}; "
                              "pass --judge-model as well")
    raise ValueError(f"--judge-provider {provider} has no default judge model; pass --judge-model")


def default_judge(answerer: str | None, provider: str | None = None,
                  answerer_provider: str | None = None) -> tuple[str, str]:
    """A (model, provider) judge that is not the answerer, when the caller did not name one.

    Every surface (``novelty``, ``benchmark``, ``eval``, ``evaluate``, ``arms``, ``subjects``,
    ``answer_formats`` and the library classes) takes its judge from here. The default judge,
    unless it is the model under measurement (by ``same_model``, so a Bedrock
    ``us.anthropic.claude-...`` id counts too) or of the answerer's family (by ``vendor_of``);
    then the default generator, under the same test. With no default left that is of another
    family, this raises ``JudgeIsAnswerer``. With ``provider`` (an explicit ``--judge-provider``) only a default that runs
    there is taken: its own provider, or Bedrock for a name in ``BEDROCK_MODEL_IDS``. Pairing
    the provider with a model of another provider would send e.g. ``bedrock/gpt-6.1-sol``, so
    with no such default this raises instead. On ``claude-cli`` the judge is the first Claude
    alias (``opus``, ``sonnet``, ``haiku``) of another family than the answerer. A ``claude-cli``
    ``answerer_provider`` with no ``provider`` judges on the same CLI; the other CLIs keep the API default.
    ``answerer`` ``None``
    (a command with no answerer) excludes nothing.

    Raises:
        JudgeIsAnswerer: ``provider`` runs a default judge, but it is ``answerer``.
        ValueError: ``provider`` runs no default judge at all.
    """
    if provider is None and answerer_provider in _FOLLOWS_ANSWERER_CLI:
        provider = answerer_provider
    # Hard-coded for claude-cli; a second CLI backend needs its own alias list here (and its own entry above).
    if provider == "claude-cli":
        return _claude_cli_judge(answerer, provider)
    return _default_pair(answerer, provider)


def apply_default_judge(args, *, matrix: bool, named: bool) -> None:
    """Fill ``args.judge_model`` (and ``judge_provider`` on a CLI answerer) with :func:`default_judge`.

    The answerer is ``args.model`` and ``args.provider``, unless *matrix*: the cells of a matrix set their own
    models, so the top-level one is no answerer. *named* says the caller gave ``--judge-provider``, so a CLI answerer
    does not move the judge to its own CLI. A run that does not judge (no ``--judge``) keeps the base default instead
    of the refused one. Raises :class:`JudgeIsAnswerer` or ``ValueError`` when no judge can be picked.
    """
    answerer, answerer_provider = (None, None) if matrix else (getattr(args, "model", None),
                                                               getattr(args, "provider", None))
    follow_answerer = answerer_provider in _FOLLOWS_ANSWERER_CLI and not named
    try:
        judge_model, picked = default_judge(answerer, None if follow_answerer else args.judge_provider,
                                            answerer_provider)
    except JudgeIsAnswerer:
        if getattr(args, "judge", True):
            raise
        args.judge_model, _ = default_judge(None, args.judge_provider)
        return
    args.judge_model = judge_model
    if follow_answerer:
        args.judge_provider = picked


def refuse_judge_model(provider: str, model: str, *, named: bool, answerer_provider: str | None,
                       separate_flags: bool = False) -> str:
    """The refusal for a judge *model* the CLI judge *provider* cannot take.

    A judge provider that was not named was moved there by the answerer's CLI: say so, and ask for the flag that
    picks another family, not for a flag the user did not pass.
    """
    if not named and provider == answerer_provider:
        flags = "--judge-provider PROVIDER --judge-model MODEL" if separate_flags else "--judge PROVIDER/MODEL"
        return (f"judge {model!r} is not a Claude model (sonnet, haiku, opus or a claude-* id), and the judge "
                f"follows --model {provider}: pass a judge from another family, {flags}")
    if separate_flags:
        return (f"judge provider {provider} takes a Claude model (sonnet, haiku, opus or a claude-* id), "
                f"not {model!r}: pass --judge-model <Claude model>")
    return (f"--judge {provider}/ takes a Claude model (sonnet, haiku, opus or a claude-* id), "
            f"not {model!r}: pass --judge {provider}/<Claude model>")


def infer_judge_provider(args) -> None:
    """Infer the provider for an explicit judge model on a direct-API route."""
    model = getattr(args, "judge_model", None)
    if getattr(args, "judge_provider_named", False) or model is None or model is JUDGE_MODEL_FOR_PROVIDER:
        return
    fallback = getattr(args, "judge_provider", None) or getattr(args, "provider", None)
    provider = direct_model_provider(model, fallback, claude_alias=True)
    if provider != fallback:
        args.judge_provider = provider


def follow_answerer_cli(args, *, matrix: bool, named: bool) -> None:
    """An explicit ``--judge-model`` with ``--judge-provider`` left out judges on a CLI answerer's CLI.

    The left-out judge model already does (:func:`apply_default_judge`); an alias given by name, such as ``haiku``,
    must not reach the Anthropic API, where it is not a model id. A run that does not judge is left alone.
    """
    answerer_provider = None if matrix else getattr(args, "provider", None)
    if (named or not getattr(args, "judge", True) or getattr(args, "judge_model", None) is None
            or answerer_provider not in _FOLLOWS_ANSWERER_CLI):
        return
    args.judge_provider = answerer_provider
