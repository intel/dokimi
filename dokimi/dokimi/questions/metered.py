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
    """One analyzer run's model calls: the usage of each is added to ``spend`` and, with a cap, checked first.

    With a cap, a call's list-price estimate (``reply_tokens`` assumed back) is held from the cap while the call
    is in flight, so ``--concurrency`` calls cannot pass ``--max-usd`` together; a call that raises gives it back.
    """

    def __init__(self, model: str, provider: str, cap: Optional[SpendCap], reply_tokens: int = 0):
        self.model = model
        self.provider = provider
        self.cap = cap
        self.reply_tokens = reply_tokens
        self.spend = Spend()
        self._lock = threading.Lock()

    def _estimate(self, prompt: str) -> float:
        """The call's list price, as ``spend_preview`` prices it; 0 when it has none (the cap refuses that on record)."""
        from dokimi.spend_preview import price_calls

        return price_calls([prompt], self.model, self.provider, self.reply_tokens)["usd"] or 0.0

    def __call__(self, prompt: str,
                 call: Callable[..., Tuple[str, UsageRecord]]) -> str:
        """Make one call through ``call`` (the caller passes its ``llm_call_with_usage``) and return the reply text."""
        held = self._estimate(prompt) if self.cap is not None and self.cap.limit_usd is not None else 0.0
        if self.cap is not None:
            self.cap.before_call(self.model, reserve_usd=held)
        try:
            text, usage = call(prompt, model=self.model, provider=self.provider)
        except BaseException:
            if self.cap is not None:
                self.cap.release_usd(held)
            raise
        with self._lock:
            self.spend.add_call(usage)
        if self.cap is not None:
            self.cap.record(usage, self.model, reserve_usd=held)
        return text
