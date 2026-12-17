<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`skill routing` and `catalog routing` with no usable query keep the result already at
  `--out`.** The `no_queries` record used to replace a finished (or partial, or failed) routing
  result there; now it is written only where no routing result is, and the message says the
  earlier result was kept. The exit code (2) is unchanged (#687).
