<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **Internal: the task build and verifier timeouts share one helper.** No behaviour change:
  `build_timeout_sec` and `verifier.timeout_sec` are read as before, and an unset or non-numeric
  value still takes the default.
