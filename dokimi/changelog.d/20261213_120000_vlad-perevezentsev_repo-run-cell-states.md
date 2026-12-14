<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo run --force` keeps a finished cell until its rerun lands** — the old cell waits in `<batch>/_eval/replaced/` while the rerun runs, and comes back when the rerun writes no `result.json` (a harness crash, an error preparing or starting the cell, Ctrl-C), so the paid result is not lost and the next run reuses it; the log says so, and the rerun's files (its `agent.stderr`) go to `_eval/unfinished/<cell>`. An old result of another execution (a `--force` after the harness changed), which the next run would refuse, stays in `_eval/replaced/` instead, named in the log, and the cell runs again on the next run. A run killed meanwhile is settled by the next run of the batch before it reads any cell. (#687)
- **`eval check` reports a flaky oracle on a host short only on CPUs as `flaky`** — such a host still runs the oracle twice, and two runs that differ made the task `unsupported`, which `--allow-unsupported` lets through. A flake seen there is now `flaky` (exit 1), as a broken oracle there is `broken`. (#687)
