<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo hits judge --max-usd` exits 3 (inconclusive) when the cap or a call with no price stops it** — the cells judged before the stop keep their `hits_judged.json` and `--json` prints status `budget_stopped`, as before; the exit was 1. A run stopped by 3 judge calls in a row failing with one error still exits 1.
