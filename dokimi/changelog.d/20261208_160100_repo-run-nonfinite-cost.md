<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo run --max-usd` stops on a cell whose trace reports a NaN or negative cost** — a `total_cost_usd` of `NaN` made the batch total NaN from that cell on, so the cap stopped nothing (4 of 4 cells ran under a cap that stops after 2) and `_eval/spend.json` held `NaN`, which the next invocation refused. A negative cost lowered the total, and an infinite one left an unusable `spend.json`. A cost that is not a finite number of 0 or more is now read as unknown, as one that is missing: `cost_usd` is `null`, `trace_errors` names the value, and the batch charges the cell its cap. A finite cost of 0 or more is kept as it was.
