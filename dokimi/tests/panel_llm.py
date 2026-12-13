# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Fakes of the panel's provider call, ``dokimi.eval.panel.llm_call_with_usage``, for tests that
script the reply text alone."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Callable, Iterator
from unittest.mock import MagicMock, patch

from dokimi.metrics.usage import UsageRecord


def with_usage(fake: Callable[..., Any]) -> Callable[..., Any]:
    """*fake*, a reply-text call, as the panel's ``(text, usage)`` call, with an empty usage row."""
    return lambda *args, **kwargs: (fake(*args, **kwargs), UsageRecord())


@contextmanager
def panel_llm(**mock_kwargs: Any) -> Iterator[MagicMock]:
    """Patch the panel's provider call with a ``MagicMock(**mock_kwargs)`` of the reply text alone.

    The mock is yielded, so ``call_count`` and ``call_args`` read as they would on a direct patch.
    """
    text = MagicMock(**mock_kwargs)
    with patch("dokimi.eval.panel.llm_call_with_usage", side_effect=with_usage(text)):
        yield text
