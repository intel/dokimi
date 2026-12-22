<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` reads a bare glob in a list item under a directory item in that directory, and names the match nearest the claim.** A glob with no `/` (`` `kern_*.hpp` ``) in a list item nested under one whose code span names a directory (`` - Sources in `mkl/` ``) is read as `mkl/kern_*.hpp`, as a bare name there already is: `ok` when something in `mkl/` matches, else `fail` with `mkl/ exists but nothing in it matches kern_*.hpp; a bare glob in a list item under one that names mkl/ is read there`, so deleting the files it lists fails without `--baseline`. Elsewhere a bare glob is still `ok_basename`, and its reason now names the match nearest the claim (under a directory the same list item names, then the one sharing the most directories with the guidance file, a match inside a submodule last) rather than the first by file name. A repository with such a stale glob under a directory item can see a new failure (#1949, #1728).
