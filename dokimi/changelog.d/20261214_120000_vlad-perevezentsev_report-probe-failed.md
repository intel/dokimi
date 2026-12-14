<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo report` lists a cell left unrun by a failed host probe as probe failed, not missing.** `repo run` now writes a `probe_failed.json` with the reason into each such cell (keeping what an earlier run left there), and the report prints `probe failed (not run; rerun on a host whose probe works): <task>, N cell(s): <reason>` and gives the cells under `probe_failed` instead of `missing`; the run's exit code 1 and message are unchanged, and a later run whose probe works removes the marker (#687).
