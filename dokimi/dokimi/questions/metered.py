# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The metered model call shared by the question analyzers: the cap is checked before a call and the call's usage
is recorded after it, so ``--max-usd`` can stop a run between calls."""

from __future__ import annotations

import threading
from typing import Callable, Optional, Tuple

from dokimi.metrics.usage import UsageRecord
from dokimi.spend import Spend, SpendCap


class MeteredCalls:
    """One analyzer run's model calls: the usage of each is added to ``spend`` and, with a cap, checked first."""

    def __init__(self, model: str, provider: str, cap: Optional[SpendCap]):
        self.model = model
        self.provider = provider
        self.cap = cap
        self.spend = Spend()
        self._lock = threading.Lock()

    def __call__(self, prompt: str,
                 call: Callable[..., Tuple[str, UsageRecord]]) -> str:
        """Make one call through ``call`` (the caller passes its ``llm_call_with_usage``) and return the reply text."""
        if self.cap is not None:
            self.cap.before_call(self.model)
        text, usage = call(prompt, model=self.model, provider=self.provider)
        with self._lock:
            self.spend.add_call(usage)
        if self.cap is not None:
            self.cap.record(usage, self.model)
        return text
