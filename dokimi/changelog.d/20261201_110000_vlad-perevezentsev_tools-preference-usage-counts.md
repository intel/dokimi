<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`tools preference` reads a token count a provider sends as a string** —
  a usage count such as `"12"` made the run's `usage` block raise
  `TypeError` after every call had been made, so no artifact was written.
  The block is now summed by `dokimi.spend.Spend` like the other cost totals:
  `"12"` counts as 12, and a count that is no number, or past the float range,
  as 0 (a count of `10 ** 400` was written as is).
