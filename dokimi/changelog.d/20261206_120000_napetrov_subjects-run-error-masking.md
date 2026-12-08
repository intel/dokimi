<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`subjects run` reports the error that stopped an awareness matrix, even when recording that product
  also fails.** A failure to record a product's cells replaced the matrix's error (or a stop) as it
  propagated. The error that stopped the matrix is raised; the recording failure is printed to stderr
  (`Error: recording <product> also failed: ...`). The cells recorded before the stop are still listed.
