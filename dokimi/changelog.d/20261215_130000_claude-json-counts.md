<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A `claude -p` result whose token count or `num_turns` is not a finite number of 0 or more no longer raises or counts as a number** — an `Infinity`, `NaN` or `n/a` raised `OverflowError` or `ValueError` out of the Docker solver's result parse and of the check for a CLI that made no attempt, while a negative, `true` or a numeric string was taken as a count. Such a value is now read as not reported: the count is 0 in the totals, `num_turns` leaves one call, and `reported_counts` drops the field. A numeric string used to count (`"7"` was 7) and now does not; the CLI writes counts as numbers. (#1978)
