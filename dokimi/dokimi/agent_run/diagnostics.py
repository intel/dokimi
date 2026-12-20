# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Diagnose unavailable host agent sessions from process results and transcripts."""

import re

from dokimi import process
from dokimi.repos.transcript import Transcript

from .container import model_activity

_ENV_ERROR = re.compile(
    r"api error|proxyerror|proxy error|stream disconnected|throttlingexception|serviceunavailable|"
    r"reconnecting|connection (?:refused|timed out)|certificate verify failed|enotfound|"
    r"(?:missing|no) (?:required )?(?:gpu|docker)|gpu (?:is )?not available|unauthorized|authentication failed|"
    r"invalid api key|failed to connect|invalid model|model not found",
    re.IGNORECASE,
)
_INSTALL_ENV_ERROR = re.compile(r"rate[ _-]limit|" + _ENV_ERROR.pattern, re.IGNORECASE)


def unavailable_reason(proc: process.Completed, trace: Transcript, *, install_session: bool = False) -> str | None:
    """Diagnose route failures, including install-session errors where no verifier evidence may exist."""
    if proc.returncode in {126, 127}:
        return "agent executable is unavailable"
    if proc.ok and not trace.is_error and trace.answer:
        return None
    diagnostics = [proc.stderr, *trace.errors]
    if install_session and trace.is_error:
        errors = trace.final_record.get("errors")
        if isinstance(errors, list):
            diagnostics.extend(error for error in errors if isinstance(error, str))
    if not model_activity(trace):
        diagnostics.append(trace.answer)
    environment_error = _INSTALL_ENV_ERROR if install_session else _ENV_ERROR
    if environment_error.search("\n".join(diagnostics)):
        return "agent could not reach its model or environment"
    if not proc.timed_out and not (trace.result_seen or trace.events or trace.answer):
        return "agent did not start or produced no usable transcript"
    return None
