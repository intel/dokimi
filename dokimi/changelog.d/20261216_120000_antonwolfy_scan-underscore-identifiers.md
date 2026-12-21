<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`repo scan` checks a SCREAMING_CASE name or a capital-first word after leading underscores as an identifier.** A code span such as `` `_FFT_PRIVATE` ``, `` `__MKL_X__` ``, `` `_NPY_INT32` ``, `` `_Fft` `` or `` `__Fft2D` `` is now an `identifier` claim, `ok` when a tracked non-doc file has it; a missing one is `fail` (`unresolved_identifier` under the default `identifiers` setting), and a missing ALL_CAPS one is `unresolved`, as `NPY_INT32` is. A repository with `identifiers = "fail"` can see a new failure. `_A` and `_ABC` stay plain text (#1747).
