# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``guidance`` block of a repository manifest, read for :mod:`.manifest` (docs/repo-evaluation-contract.md §2)."""

from __future__ import annotations

from typing import Any

from .instruction_rules import expand_instruction_globs


def guidance_problems(raw: dict[str, Any]) -> list[str]:
    """The schema leaves ``globs`` optional, so a version widened in place stays valid: one of the two is needed here."""
    return [] if {"globs", "instructions"} & raw["guidance"].keys() else ["guidance: give globs, or instructions: all (contract §2)"]


def guidance_fields(guidance: dict[str, Any]) -> dict[str, Any]:
    """The manifest fields of ``guidance``: with ``instructions: all`` the instruction globs follow the declared ones."""
    declared = tuple(guidance.get("globs") or ())
    fields = {"also_scan": tuple(guidance.get("also_scan") or ()), "scan_config": guidance.get("scan_config")}
    if guidance.get("instructions") != "all":
        return {**fields, "guidance_globs": declared}
    return {**fields, "guidance_globs": expand_instruction_globs(declared), "instructions_all": True, "declared_globs": declared}
