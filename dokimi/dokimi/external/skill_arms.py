# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Set up proposal evaluations with the same input refusals as arms run."""

from dokimi.eval.arms_run import ArmsRunConfig, PreparedArms, prepare_arms, run_prepared
from dokimi.files import InputError


def prepare(config: ArmsRunConfig, specs: list[str], questions: list[dict]) -> PreparedArms:
    # Proposal arms use the default sampling settings, so setup makes no provider calls.
    try:
        return prepare_arms(config, specs, questions)
    except InputError:
        raise
    except ValueError as exc:
        raise InputError(str(exc)) from exc


def run_arms(config: ArmsRunConfig, specs: list[str], questions: list[dict]) -> dict:
    return run_prepared(prepare(config, specs, questions), config, questions)
