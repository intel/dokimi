<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`eval score pointwise`, `eval judge validate`, `eval judge wording`: `--dry-run` and `--max-usd X`.** `--dry-run` prints the judge calls and their estimated cost at list prices, then exits 0: no model is called, no judge client is built, nothing is written. `--max-usd X` refuses the run before its first call (exit 3, "no call was made") when the estimate is over `X`, has no list price, or the run uses a CLI login. The cap is checked once, on the estimate; there is no stop mid-run, so a run can cost more than estimated. `eval judge validate --mode pairwise` is not priced and refuses both flags.

  Wording plans include the sampling probe when `--judge-temperature` is set. Pointwise and validity plans refuse unsupported judge settings before pricing.
