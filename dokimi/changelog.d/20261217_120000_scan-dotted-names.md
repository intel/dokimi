<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` reads a `{a,b}` brace in a backticked dotted name as alternatives.** `pkg.interfaces.{numpy_fft, scipy_fft}`, with or without the blank after the comma, is one identifier claim, `ok` when every alternative is and otherwise the first failing alternative's status with that alternative in the reason, as a path brace is; it gave no claim, so renaming one of the modules passed (#2093).
