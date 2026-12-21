<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`repo scan` reads a bare name of a directory of the tree, such as the example directory `onemkl_gemv`, as `ok_stem`** — it failed under `identifiers = "fail"` unless some file held the word, while a file stem was `ok_stem`; the reason names the directory (`` `onemkl_gemv` names the directory examples/pybind11/onemkl_gemv ``), a directory that holds only a README counts, a file stem of that name is read first, and a `::` or dotted name keeps its own check.
