<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`eval judge agreement` and `eval questions refine`: `--dry-run` and `--max-usd X`.** `--dry-run` prints the paid calls and their estimated cost at list prices, then exits 0: no model is called, no judge or model client is built, nothing is written. `--max-usd X` refuses the run before its first call (exit 3) when the estimate is over the cap or the model has no list price. `eval judge agreement` plans each `--judge` judge's calls from the arms file, with no judge built; `eval questions refine` plans its gap-fill calls (`--fill-gaps`), so a refine without `--fill-gaps` makes no paid call and is never refused by the cap. An `eval judge agreement` with nothing to compare exits 2 under `--dry-run`, as the run does. Before this, `eval questions refine --dry-run --fill-gaps` still called the model.
