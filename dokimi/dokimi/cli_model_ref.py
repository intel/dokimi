# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``--model P/M`` and ``--judge P/M``: one flag for a model and its provider (issue #94 §2.4, F1b model concept).

The old ``--provider`` and ``--judge-provider`` flags are gone; their value moved into the front of the model flag.
A value whose part before the first slash is a provider on the leaf sets the provider too. A bare Claude or
GPT model ID infers its provider on direct-API leaves. Aliases and other model names keep the leaf's default.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable

from dokimi.llm import ANSWER_PROVIDERS, PROVIDER_ALIASES, is_litellm_route
from dokimi.model_names import direct_model_provider

_KNOWN_PROVIDERS = frozenset((*ANSWER_PROVIDERS, *PROVIDER_ALIASES))


class ProviderModelAction(argparse.Action):
    """Store the model; when the value names a provider, store that provider in ``provider_dest`` too.

    A prefix that names a provider dokimi knows, but not one this command takes, is refused: the value
    was meant as a provider, and running it as a model name on the default provider would hide the mistake.
    A recognized bare LiteLLM route keeps the OpenAI adapter on direct-API leaves.
    Any other prefix (``meta-llama/x`` on openrouter) is a model name.
    """

    def __init__(self, option_strings, dest, *, provider_dest: str, providers: Iterable[str],
                 known: Iterable[str] = (), named_dest: str | None = None, **kwargs):
        self.provider_dest = provider_dest
        self.providers = tuple(providers)
        self.known = frozenset(known)
        self.named_dest = named_dest
        super().__init__(option_strings, dest, **kwargs)

    def __call__(self, parser, namespace, values, option_string=None):
        provider, sep, model = str(values).partition("/")
        if sep and provider in self.providers:
            if not model.strip():
                parser.error(f"{option_string} {provider}/ has no model: pass {option_string} {provider}/<MODEL>")
            setattr(namespace, self.provider_dest, provider)
            if self.named_dest:
                setattr(namespace, self.named_dest, True)
            prefix, nested, _ = model.partition("/")
            # Preserve explicit OpenAI routing only when a bare nested name would redirect.
            keeps_openai = provider == "openai" and nested and prefix not in self.known and is_litellm_route(prefix)
            setattr(namespace, self.dest, values if keeps_openai else model)
        elif sep and provider in self.known:
            parser.error(f"{option_string}: `{provider}` is not a provider for this command; "
                         f"use one of {', '.join(sorted(self.providers))}")
        else:
            if not str(values).strip():
                parser.error(f"{option_string} has no model: pass {option_string} <MODEL>")
            fallback = parser.get_default(self.provider_dest)
            # A recognized LiteLLM route keeps the legacy OpenAI adapter on
            # direct-API leaves. A namespace such as meta-llama is still just a model name.
            if sep and fallback in ("openai", "anthropic") and "openai" in self.providers and is_litellm_route(provider):
                fallback = "openai"
            inferred = direct_model_provider(str(values), fallback)
            setattr(namespace, self.provider_dest, inferred if inferred in self.providers else fallback)
            if self.named_dest:
                setattr(namespace, self.named_dest, False)
            setattr(namespace, self.dest, values)


def add_model_flag(parser: argparse._ActionsContainer, option: str, *, dest: str, provider_dest: str,
                   providers: Iterable[str], default_model: object, default_provider: str | None,
                   named_dest: str | None = None, help: str | None = None, required: bool = False) -> argparse.Action:
    """Add ``option PROVIDER/MODEL`` storing the model in ``dest`` and the provider in ``provider_dest``.

    ``default_provider`` is the fallback when the model reference does not select a provider.
    """
    action = parser.add_argument(
        option, dest=dest, action=ProviderModelAction, provider_dest=provider_dest, providers=tuple(providers),
        known=_KNOWN_PROVIDERS, named_dest=named_dest,
        default=default_model, metavar="PROVIDER/MODEL", help=help, required=required,
    )
    parser.set_defaults(**{provider_dest: default_provider})
    return action
