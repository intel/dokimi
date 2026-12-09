<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan --fail-on fail`: a failed claim the gate counts is an `error` finding** — it was a `warn` finding, so `report summary --format annotations` wrote it as a `::warning` at its file and line while the one `::error` of the failed gate, `failed: N claim(s) failed`, had neither. Under the gate a failed claim the baseline does not hold is now an `error` finding (`::error file=...,line=...`, SARIF level `error`); a baselined failure stays `info`, a scan without the gate keeps `warn`, and the exit code, status, reason and counts are unchanged (#1755).
