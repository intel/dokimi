# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Diagnose unavailable host agent sessions from process results and transcripts."""

import re

from dokimi import process
from dokimi.repos.transcript import Transcript

from .container import model_activity

_ENV_ERROR = re.compile(
    r"api error|proxyerror|proxy error|stream disconnected|throttlingexception|serviceunavailable|"
    r"rate[ _-]limit|reconnecting|connection (?:refused|timed out)|certificate verify failed|enotfound|"
    r"(?:missing|no) (?:required )?(?:gpu|docker)|gpu (?:is )?not available|unauthorized|authentication failed|"
    r"invalid api key|failed to connect|invalid model|model not found",
    re.IGNORECASE,
)


def unavailable_reason(proc: process.Completed, trace: Transcript) -> str | None:
    """Return a safe diagnosis when the trace or process signals an unavailable environment."""
    if proc.returncode in {126, 127}:
        return "agent executable is unavailable"
    if proc.ok and not trace.is_error and trace.answer:
        return None
    diagnostics = [proc.stderr, *trace.errors]
    if trace.is_error:
        errors = trace.final_record.get("errors")
        if isinstance(errors, list):
            diagnostics.extend(error for error in errors if isinstance(error, str))
    if not model_activity(trace):
        diagnostics.append(trace.answer)
    if _ENV_ERROR.search("\n".join(diagnostics)):
        return "agent could not reach its model or environment"
    if not proc.timed_out and not (trace.result_seen or trace.events or trace.answer):
        return "agent did not start or produced no usable transcript"
    return None
