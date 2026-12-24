# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Process points based on the host harness's observed session."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from dokimi.files import InputError
from dokimi.process import Completed
from dokimi.repos.event_format import followed_path
from dokimi.repos.shell_walk import standalone_command
from dokimi.repos.transcript import Transcript

from .scoring import PROCESS_POINTS


@dataclass(frozen=True)
class UsageProcess:
    max_seconds: float
    max_output_tokens: int
    docs_file: str
    docs_url: str
    recovery_command: str | None

    @classmethod
    def load(cls, task_name: str, verifier: dict[str, Any]) -> UsageProcess | None:
        if "usage_process" not in verifier:
            return None
        config = verifier["usage_process"]
        required = {"max_seconds", "max_output_tokens", "docs_file", "docs_url"}
        message = f"{task_name}: verifier.usage_process"
        if not isinstance(config, dict) or not required <= config.keys() <= required | {"recovery_command"}:
            raise InputError(f"{message} needs max_seconds, max_output_tokens, docs_file and docs_url")
        seconds, tokens = config["max_seconds"], config["max_output_tokens"]
        if (type(seconds) not in (int, float) or seconds <= 0
                or (isinstance(seconds, float) and not math.isfinite(seconds))
                or type(tokens) is not int or tokens <= 0):
            raise InputError(f"{message} needs positive time and output-token budgets")
        docs_file, docs_url, recovery = config["docs_file"], config["docs_url"], config.get("recovery_command")
        for key, value in (("docs_file", docs_file), ("docs_url", docs_url), ("recovery_command", recovery)):
            if key in config and (not isinstance(value, str) or not value.strip()):
                raise InputError(f"{message}.{key} needs a nonempty string")
        return cls(seconds, tokens, followed_path(docs_file), docs_url, recovery)

    def apply(self, verdict: dict[str, Any], process: Completed, trace: Transcript) -> dict[str, Any]:
        if verdict["verdict"] == "INCONCLUSIVE":
            return verdict
        points = dict.fromkeys(PROCESS_POINTS, 0)
        if verdict["verdict"] == "PASS":
            observed = {
                "friction": process.ok and not trace.is_error,
                "speed": process.ok and 0 < process.elapsed_sec <= self.max_seconds,
                "efficiency": (trace.output_tokens_complete and trace.output_tokens is not None
                               and 0 < trace.output_tokens <= self.max_output_tokens),
                "recovery": self.recovery_command is not None and _recovered(trace, self.recovery_command),
                "docs": self.docs_file in trace.reads(require_success=True) and self.docs_url in trace.answer,
            }
            points = {key: PROCESS_POINTS[key] if earned else 0 for key, earned in observed.items()}
        return {**verdict, "process_points": points, "points": verdict["result_points"] + sum(points.values())}


def _recovered(trace: Transcript, command: str) -> bool:
    failed: set[str] = set()
    for event in trace.command_results:
        text = event.get("text", "").strip()
        if event.get("denied") or not (text == command or text.startswith(command + " ")):
            continue
        code = event.get("rc")
        if type(code) is not int or not standalone_command(text):
            continue
        if code == 0 and text in failed:
            return True
        if code != 0:
            failed.add(text)
    return False
