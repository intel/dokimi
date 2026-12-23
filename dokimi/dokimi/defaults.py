# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Central defaults for benchmark runs.

Keep user-facing CLI defaults in one place so docs, commands, and tests do not
quietly drift. Model names are LiteLLM/provider-facing strings.

Every surface — `benchmark`, `answers`, `eval`, `arms`, `subjects`, `evaluate`,
`questions`, `personas`, `novelty` and the library classes behind them — takes
its answerer, judge and generator from the three pairs below, so a delta taken
with default flags on one surface was answered and scored by the same models as
one taken on another. The judge is a different family from the answerer, which
keeps the judge-independence warning quiet.

Changed 2026-10-13, when several surfaces still defaulted to an obsolete small
OpenAI model and the rest to gpt-5.5 + claude-sonnet-4-5: results taken with
default flags before that are not comparable with ones taken after; re-baseline
(docs/benchmarking-and-comparison.md, "Default models").

Changed 2026-12-16: the answer model is claude-haiku-5-5 (was gpt-6.1-sol) and the
judge is gpt-6.2-sol (was claude-sonnet-5-5). The lower-priced answerer
reduces the default pipeline's list cost. The default API pair uses two vendors. The generator stays gpt-6.1-sol. Results taken with default flags before
this date are not comparable with ones taken after; re-baseline
(docs/benchmarking-and-comparison.md, "Default models").
"""

import os
from typing import Any, Mapping

DEFAULT_ANSWER_PROVIDER = "anthropic"
DEFAULT_ANSWER_MODEL = "claude-haiku-5-5"
DEFAULT_JUDGE_PROVIDER = "openai"
DEFAULT_JUDGE_MODEL = "gpt-6.2-sol"
DEFAULT_GENERATOR_PROVIDER = "openai"
DEFAULT_GENERATOR_MODEL = "gpt-6.1-sol"
#: The model that writes need graphs and maps evals onto them (``eval graph``, ``eval coverage``, #331):
#: the one the experiments measured. Not the judge default, which is another model.
DEFAULT_EXTRACT_MODEL_REF = "amazon-bedrock/us.anthropic.claude-sonnet-5-5"

#: Bare model names -> the Bedrock inference-profile ids they run under (Bedrock rejects a bare name).
#: A name that already is a Bedrock id (it has a dot) or an ARN is never looked up.
BEDROCK_MODEL_IDS = {
    "claude-opus-5-5": "us.anthropic.claude-opus-5-5",
    "claude-sonnet-5-5": "us.anthropic.claude-sonnet-5-5",
    "claude-haiku-5-5": "us.anthropic.claude-haiku-5-5",
    "gpt-6.2-sol": "us.openai.gpt-6.2-sol",
}


def bedrock_profile(model: str) -> str | None:
    """The Bedrock id a bare name in ``BEDROCK_MODEL_IDS`` runs under, else ``None``.

    For a Claude name, the family's ``ANTHROPIC_DEFAULT_{SONNET,OPUS,HAIKU}_MODEL`` wins when it
    names the same model under another profile (``eu.anthropic.claude-sonnet-5-5``), so a run
    outside the US can keep its regional profile. One naming another model (a box pinned
    to an older Sonnet) is ignored: it would silently swap the model, the judge included.
    """
    profile = BEDROCK_MODEL_IDS.get(model)
    if profile is None or not model.startswith("claude-"):
        return profile
    family = model.split("-")[1].upper()
    override = os.environ.get(f"ANTHROPIC_DEFAULT_{family}_MODEL", "")
    if "." in override and override.rsplit("anthropic.", 1)[-1].startswith(model):
        return override
    return profile


class _JudgeModelForProvider(str):
    """``--judge-model`` left out: ``dokimi.cli.parse_args`` resolves it with :func:`dokimi.judge_rule.default_judge`."""


#: The ``--judge-model`` default of every command that also takes ``--judge-provider``
#: (``novelty`` picks its own). Code that builds its arguments without
#: ``dokimi.cli.parse_args`` reads it as ``DEFAULT_JUDGE_MODEL``.
JUDGE_MODEL_FOR_PROVIDER = _JudgeModelForProvider(DEFAULT_JUDGE_MODEL)
JUDGE_MODEL_HELP = (f"Judge model (default: the default judge for the judge provider, "
                    f"unless it is the answerer's family: {DEFAULT_JUDGE_MODEL} on {DEFAULT_JUDGE_PROVIDER} "
                    f"and amazon-bedrock, opus on claude-cli (sonnet when the answerer is opus); "
                    f"the other providers, anthropic included, need this flag)")

# Decision (2026-03-04): one fixed semantic retrieval config.
DEFAULT_RETRIEVAL_TOP_K = 3
TOP_K_HELP = (f"Docs to ask the doc source for, before reranking (default: retrieval.top_k of config/products.yaml, "
              f"else {DEFAULT_RETRIEVAL_TOP_K})")

# Answering/judging method version, stamped into answers and eval artifacts; bump it when a change moves scores.
# v1 unstamped (before #228 step 2), v3 DocTreatment retrieval (3), v4 ArmRunner (4c, 6); compare is to refuse a mix.
ANSWERING_METHOD_VERSION = 4
#: The method of the ``Judge.evaluate_answers`` loop (``eval score``), and of ``answers generate`` before #228 step 6.
ANSWERER_METHOD_VERSION = 3
#: The version of an artifact that carries no stamp (written before ANSWERING_METHOD_VERSION existed).
LEGACY_ANSWERING_METHOD_VERSION = 1


def answers_method_version(meta: Mapping[str, Any]) -> int:
    """The method_version an answers artifact carries; absent or null is legacy, else a positive int."""
    value = meta.get("method_version")
    if value is None:
        return LEGACY_ANSWERING_METHOD_VERSION
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"method_version must be a positive integer, got {value!r}")
    return value


DEFAULT_MAX_TOKENS_PER_QUESTION = 4000
DEFAULT_CONCURRENCY = 5
DEFAULT_RESULTS_SUFFIX = "_final"
