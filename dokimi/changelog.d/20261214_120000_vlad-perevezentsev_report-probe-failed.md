<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo report` lists a cell left unrun by a failed host probe as probe failed, not missing.** `repo run` now writes a `probe_failed.json` with the reason into each such cell (an earlier run's files stay, except an old `unsupported.json`), and the report prints `probe failed (not run; rerun on a host whose probe works): <task>, N cell(s): <reason>` and gives the cells under `probe_failed` instead of `missing` (`repo compare` no longer counts them missing either, and `repo security` names why they are unfinished); the run's exit code 1 and message are unchanged, and a later run whose probe works removes the marker (#687).
