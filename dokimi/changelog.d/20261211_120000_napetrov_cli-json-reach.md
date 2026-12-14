<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo reach`: `--json`.** Prints one `cli_output.v1` document: the `guidance_reach.v1` payload under `data`, or the plan with `--dry-run`. A scenario that errored is `status` `failed` and exit 1; the cost block counts every rep and the sign-in preflight call, and one call without a price makes it unpriced. `--from` prints the saved probe and spends nothing. An input error exits 2 and names the leaf's `--help`.
  The receipt body is written to its file. Failed writes retain the probe and its cost in the failure document; a run that stops after paid calls (a failed trace write, exit 5) still counts each call made.

### Changed

- **`repo skill-reach`: a missing sign-in is error code `no_credentials`.** It still exits 2 and names the leaf's `--help`; before, its `--json` document said `input`.
