<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo run --force` keeps a finished cell until its rerun lands** — the old cell waits in `<batch>/_eval/replaced/` while the rerun runs, and comes back when the rerun writes no `result.json` (a harness crash, an error preparing or starting the cell, Ctrl-C), so the paid result is not lost and the next run reuses it. A run killed meanwhile is settled by the next run of the batch before it reads any cell. (#687)
