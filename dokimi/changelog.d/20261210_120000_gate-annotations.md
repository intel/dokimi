<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`eval check --json --fail-on warn` reports a counted warning as an `error` finding** — the gate fails on each warning, but `validate-warning` was a `warn` finding, so `report summary --format annotations` wrote the one `::error` of the failed gate with no file and the counted warning as a `::warning`. Under `--fail-on warn` each warning is now an `error` finding at the manifest file; without it the findings stay `warn` and the exit code is unchanged.
