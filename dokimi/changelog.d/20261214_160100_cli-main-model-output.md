<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A `claude-cli` reply with a non-number `outputTokens` in `modelUsage` is parsed instead of crashing** — when `modelUsage` does not list the requested model family, the resolved model is the entry with the most output, and an `outputTokens` of `"n/a"`, NaN or an infinity raised a bare `ValueError` or `OverflowError` out of the call (not a `CliCallError`), so the reply was lost; `true` counted as 1 token. An `outputTokens` that is not a finite number of 0 or more now counts as 0.
- **A `claude-cli` reply with a bad `usage`, `total_cost_usd` or `modelUsage` is parsed instead of crashing** — a token count in `usage` of `"n/a"` or NaN raised a bare `ValueError` and `true` counted as 1 token, and a `modelUsage` that is not an object raised `AttributeError`; a `total_cost_usd` of `true`, NaN or a negative number was kept as the list cost. A token count that does not parse as a whole number of 0 or more now counts as 0, such a cost is unknown, and such a `modelUsage` names no model.
