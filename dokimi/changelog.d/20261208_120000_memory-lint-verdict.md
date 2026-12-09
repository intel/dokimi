<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A passed `memory lint --json` carries verdict `pass`** (#1722) — a run that did not fail under `--fail-on` (default `fail`) now sets `verdict: "pass"` in its `cli_output.v1` document, so `dokimi report summary` reads it as `pass`. Before, the verdict was null and the summary read `report_only`. A failed run still has `status: failed`, exit 1 and a null verdict.
