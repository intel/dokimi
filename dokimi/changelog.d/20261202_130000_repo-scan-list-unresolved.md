<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`repo scan` names its unresolved claims** (#1534) — a claim whose status is `unresolved` or `unresolved_identifier` (not `unresolved_ignored`) is now an `info` finding with the message and code a failing claim gets, so `report summary` lists it in its findings table (capped, with the "N more findings" line; the Markdown table lists errors, then warnings, then info findings, so the cap drops notices before failing claims), `--format annotations` emits a `::notice` at its file and line and `--format sarif` a `note`. A failing claim stays a `warn` finding. `counts`, `claims`, the verdicts and every exit code are unchanged. A repository with many `unresolved_identifier` claims gets one notice for each.
