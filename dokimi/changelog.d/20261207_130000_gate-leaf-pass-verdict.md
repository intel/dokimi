<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A passed gate of `repo budget`, `repo inspect` and `eval check --schema-only` carries verdict `pass` under `--json`** — a run that passed `repo budget --fail-on warn`, `repo inspect --fail-on warn|fail` or `eval check --schema-only` emitted `verdict: null`, so `dokimi report summary` read it as `report_only`. The document now carries `verdict: "pass"` when the gate flag is set and the run did not fail; `eval check --schema-only` has no flag that turns its error gate off, so a run that did not fail is a passed one and its subject carries `pass` too (it was `null`). A run without `--fail-on` and a failed gate keep a null verdict; exit codes, `status` and `reason` are unchanged.
