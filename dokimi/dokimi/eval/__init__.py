# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Evaluation module: answer generation and judging."""

from .judge import Judge
from .panel import JudgePanel

__all__ = ["Judge", "JudgePanel"]
