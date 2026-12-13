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

### Changed

- **Text mode of `content novelty probe` and `content novelty atoms`, two exit-code changes.** A `--max-usd` cap
  that stops a probe wording call now keeps the probes built so far: exit 3 with `probes.partial.json`, where it
  was exit 1 with nothing written. `content novelty atoms` refuses an unwritable `--out` with exit 2 before its
  first paid call, as `probe` does, where it failed after paying for extraction.
