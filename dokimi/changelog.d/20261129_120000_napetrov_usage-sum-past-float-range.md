<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A dollar total that passes the float range, or a usage sum with a `nan` or infinite cost, is unknown instead of `inf` or `nan`** — two finite prices of `1.5e308` summed to an `inf` run total, and `UsageRecord` addition carried a `nan` or infinite `cost_usd` into the total. A price whose sum with the run's dollars would pass the float range leaves that call unpriced, so `Spend.usd` is `None` rather than `inf`; the priced calls before it still count in `known_usd`. Adding two `Spend` totals past the float range leaves every paid priced call unpriced. `UsageRecord` addition treats negative, non-finite and out-of-range costs as unpriced, so a summed row keeps the other operand's price and reports the bad call as unpriced, and a sum that passes the float range has no cost. Non-negative prices and sums within the float range are added as before.
