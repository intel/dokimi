# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Instruction files coding harnesses read: the table lives in :mod:`dokimi.repos.instruction_rules`.

The manifest reads the same table (``guidance.instructions: all``), and ``repos.manifest`` may not import this
package, whose ``__init__`` imports the scan.
"""

from __future__ import annotations

from ..instruction_rules import (
    LARGE_INSTRUCTION_BYTES as LARGE_INSTRUCTION_BYTES,
    RULES as RULES,
    Instruction as Instruction,
    detect_instructions as detect_instructions,
)
