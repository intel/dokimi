# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Persist the narrow stream evidence needed to interpret a rule deletion."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dokimi.measure import as_float

from .docker_solver import container_skill_source
from .runner import is_errored
from .skill_treatment import _events

_LOG = logging.getLogger(__name__)
_MUTATION_TOOLS = frozenset({"Edit", "MultiEdit", "NotebookEdit", "Write"})
_BUDGET_STOP = "error_max_budget_usd"


def _tool_blocks(event: dict) -> Iterator[dict]:
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        yield from (block for block in content if isinstance(block, dict))


@dataclass
class _ReadEvidence:
    source: str
    reads: set[str] = field(default_factory=set)
    observed: bool = False
    before_edit: bool = False
    edit_requested: bool = False

    def request(self, block: dict) -> None:
        tool, identifier, args = block.get("name"), block.get("id"), block.get("input")
        if isinstance(tool, str) and tool in _MUTATION_TOOLS:
            self.edit_requested = True
        if tool == "Read" and isinstance(identifier, str) and isinstance(args, dict):
            if args.get("file_path") == self.source:
                self.reads.add(identifier)

    def result(self, block: dict) -> None:
        identifier = block.get("tool_use_id")
        if isinstance(identifier, str) and identifier in self.reads and not block.get("is_error"):
            self.observed = True
            self.before_edit |= not self.edit_requested


def _trace_receipt(stream: str, source: str | None) -> dict[str, Any]:
    receipt: dict[str, Any] = {}
    read = _ReadEvidence(source) if source is not None else None
    seen = False
    for event in _events(stream):
        seen = True
        kind = event.get("type")
        subtype = event.get("subtype")
        if kind == "system" and subtype == "init":
            if isinstance(version := event.get("claude_code_version"), str):
                receipt["claude_code_version"] = version
        if kind == "result" and isinstance(subtype, str):
            receipt["result_subtype"] = subtype
        if read is not None:
            _observe_blocks(read, event, kind)
    if read is not None and seen:
        receipt["source_read"] = read.observed
        if read.edit_requested:
            receipt["source_read_before_edit"] = read.before_edit
    return receipt


def _observe_blocks(read: _ReadEvidence, event: dict, kind: Any) -> None:
    for block in _tool_blocks(event):
        if kind == "assistant" and block.get("type") == "tool_use":
            read.request(block)
        if kind == "user" and block.get("type") == "tool_result":
            read.result(block)


def record_ablation_evidence(data: dict[str, Any]) -> None:
    """Fold receipts into result rows so the report can be regenerated offline."""
    source = data["claim_ablation"]["source"]
    for row in data["results"]:
        path = row.get("output_dir")
        if not path or row["metrics"].get("dry_run"):
            continue
        plugin = row["metrics"].get("treatment", {}).get("plugin")
        expected = container_skill_source(plugin, source) if plugin else None
        try:
            stream = (Path(path) / "solver.jsonl").read_text(encoding="utf-8", errors="replace")
            receipt = _trace_receipt(stream, expected)
        except FileNotFoundError:  # no solver stream for a failed setup
            continue
        except (OSError, RecursionError, ValueError) as exc:
            _LOG.warning("could not read ablation evidence for %s: %s", row["task"], exc)
            continue
        if receipt:
            row["metrics"]["ablation_receipt"] = receipt


def ablation_operations(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Per-arm coverage and operational outcomes over all non-preview rows."""
    rows: dict[str, list[dict[str, Any]]] = {harness: [] for harness in data["claim_ablation"]["arms"].values()}
    for row in data["results"]:
        if not row["metrics"].get("dry_run"):
            rows[row["harness"]].append(row)
    return {role: _arm_operations(rows[harness]) for role, harness in data["claim_ablation"]["arms"].items()}


def _arm_operations(rows: list[dict[str, Any]]) -> dict[str, Any]:
    metrics = [row["metrics"] for row in rows]
    receipts = [m.get("ablation_receipt", {}) for m in metrics]
    subtypes = [receipt.get("result_subtype", m.get("terminal_reason")) for receipt, m in zip(receipts, metrics, strict=True)]
    costs = [cost for m in metrics if (cost := as_float(m.get("cost_usd"))) is not None and cost >= 0]
    return {
        "rows": len(rows),
        "errored": sum(is_errored(row) for row in rows),
        "successful_results": subtypes.count("success"),
        "budget_stops": subtypes.count(_BUDGET_STOP),
        "timeouts": sum(row.get("returncode") == 124 or bool(row["metrics"].get("solver_timeout")) for row in rows),
        "priced": len(costs), "cost_usd": sum(costs) if costs else None,
        "source_reads": _observed(receipts, "source_read"),
        "source_reads_before_edit": _observed(receipts, "source_read_before_edit"),
        "versions": sorted({r["claude_code_version"] for r in receipts if "claude_code_version" in r}),
    }


def _observed(receipts: list[dict], key: str) -> str:
    counts = [receipt[key] for receipt in receipts if key in receipt]
    return f"{counts.count(True)}/{len(counts)}" if counts else "—"
