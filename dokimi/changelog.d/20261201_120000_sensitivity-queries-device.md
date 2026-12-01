<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A device given as `--queries` is refused as an input error.** `skill sensitivity ... --queries /dev/zero` read the device until memory ran out; it now exits 2 with `cannot read --queries /dev/zero: not a file`, as the other routing commands that load queries do.
