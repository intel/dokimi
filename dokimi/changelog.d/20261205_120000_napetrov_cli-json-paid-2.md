<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`--json` on five more paid leaves: `skill novelty analyze`, `catalog routing`, `skill sensitivity`,
  `eval questions analyze` and `eval questions review`.** Each prints one `cli_output.v1` document: the
  estimate under `--dry-run` (the two `eval questions` leaves also refuse under `--max-usd` before the first
  call: `budget_stopped`, exit 3), the saved result on
  success, and, after a stop, the result it kept (`budget_stopped` at exit 3, `partial` at exit 1). Where a
  run keeps no result (`eval questions analyze` writes its report only at the end, so a cap reached mid-run
  leaves none) the stop is a `failed` document that carries the cost. An input error names the leaf's
  `--help` as its `next` step. The other leaves keep their human output. Part of #94.

### Fixed

- **`tools preference`: a refused `--out` or `--items-out` path after the model calls exits 2 with its
  `next` step.** The document had an empty `next`; it now names the leaf's `--help`.
