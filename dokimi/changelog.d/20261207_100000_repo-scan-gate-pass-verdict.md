<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan --fail-on fail` that passes now carries `verdict: pass`** — a gate that passed emitted the same `--json` document as a report-only scan (`verdict: null` on the document and on every guidance-file subject), so `report summary` headed a gating job `report_only`. The document and each subject now carry `pass`, so the summary reads `pass`; without `--fail-on fail` the verdict stays null and a failed gate is unchanged (#1702).
