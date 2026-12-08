<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **The CLI flag contract is strict (#94 F1c)** — a banned flag spelling now passes only as a tombstone for its leaf or with a reason in `tests/data/cli_flags_allowlist.txt`, and a local flag whose last word is a stem the registry owns needs such a reason too, as does a local flag that is not lower kebab-case (`--sample_out`, `--sampleOut`). Contributors adding a flag get the failure at the test, not in review. No flag changes.
