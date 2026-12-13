<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`--json` on `content novelty atoms`, `content novelty probe` and `content shorten`.** Each prints one
  `cli_output.v1` document, as `content novelty analyze` already does: the atom and span counts with the span
  summary, the probe record, or the candidate table and the best candidate under `data`, with the saved file under `artifacts.out`.
  A cap stop of `atoms` or `probe` is `budget_stopped` (exit 3) and keeps its partial file; a `shorten` cap stop
  is `failed` (exit 1) and writes nothing. An input error names the leaf's `--help` as its `next` step. The
  progress and the candidate table stay on stderr. Part of #94.
