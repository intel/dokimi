<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo report` no longer rounds a cost mean below 5e-5 to `0.0`** — the summary and its JSON now hold such a mean at 2 significant digits, as the score mean does, so three reps of `4e-5` give `cost_usd` `4e-05` next to a `total_cost_usd` of `0.00012`. A stored `repo report` JSON differs from a new one only on cost rows below 5e-5. The text table still prints cost to 4 places of the stored mean, so a row below 5e-5 prints `0.0000`, except a mean from 4.95e-5 up, which is stored as `5e-05` and prints `0.0001`.
