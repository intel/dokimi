<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`skill routing`, `catalog routing` and `skill sensitivity --out-dir DIR` write a run directory.**
  `run.json`, a plan of one cell (the leaf over the skill, or the catalog root, with its model; the cards
  and the queries pinned by content), a `result.v1` and the result as `routing.v1.json` or
  `skill_sensitivity.v1.json`; `--out` is then a copy of a finished result. A finished result is
  `inconclusive` (a report, no verdict), one failed model calls left partial is `infra_error`; a
  `--max-usd` stop leaves `run.json` `incomplete` with `stop.reason` `spend_cap`, the partial result in
  `DIR`, and exits 3 as before; a `no_queries` record ends the run `failed`. `catalog routing` takes
  `--out-dir` in place of `--out`, and `catalog routing-compare BASE OTHER` reads a run for either file.
  Without `--out-dir` the leaves write where they wrote before (#94).
