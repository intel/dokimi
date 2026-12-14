<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`eval score checklist` and `eval score pairwise`: `--dry-run` and `--max-usd X`.** `--dry-run` prints the judge calls and their estimated cost at list prices, then exits 0: no judge is built, no sampling probe is sent, nothing is written. `--max-usd X` refuses the run before its first call (exit 3) when the estimate is over the cap or the judge has no list price. `eval score checklist` plans both polarities of every expected point of every checked answer, plus the sampling probe under `--judge-temperature`. `eval score pairwise` plans both orders of every compared pair; with `--escalate-model` the escalation judge is priced for every pair, an upper bound, since only undecided pairs are sent to it.
