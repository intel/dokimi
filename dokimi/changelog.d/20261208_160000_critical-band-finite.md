<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`docs check --strict` refuses a critical band that is not a finite number** — a band with `value: .nan` was below nothing, so no metric violated it and the run exited 0 where the bands 0.60 and 0.70 exit 1. `check_critical_bands` now reads the band through the reader of the score gate's floor: a band that is not a finite number exits 2 with `Error: <spec>: critical_bands.fail_on[<i>].value must be a finite number, got nan`. A finite band is compared as before, and a run without `--strict` does not read the bands.
