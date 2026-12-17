<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` reads a `{a,b}` brace in a backticked dotted name as alternatives.** `pkg.interfaces.{numpy_fft, scipy_fft}`, with or without the blank after the comma, is one identifier claim, `ok` when every alternative is and otherwise the first failing alternative's status with that alternative in the reason, as a path brace is; it gave no claim, so renaming one of the modules passed (#2093).
- **`repo scan` reads a dotted name in a nested guidance file relative to its package.** `sub.mod.Thing` in `pkg/AGENTS.md` is read at `pkg/`, the nearest of the file's directory and those above it that is inside a package and holds the first segment, and its reason names the module's file; it gave no claim, so renaming the module passed. Its `fail` stays `fail` under the default `identifiers = "unresolved"`, as one from the root does, unless another package or module of that first segment elsewhere in the tree has the name, which makes it `unresolved`, naming that one (#2088).
- **`repo scan` looks the attribute of a dotted name up in its own module or package.** `pkg.core.Widget` is `ok` only when `pkg/core.py` (or its `.pyi`, `.pyx` or `.pxd`) has `Widget`, and `pkg.Widget` only when `pkg/__init__.py` or a non-doc file under `pkg/` has it; the reason names the file. A word that only other files have, such as a vendored copy, is `fail`, naming where it is, where it used to stay `ok` when any tracked file had the word (#2084).
- **`repo scan` claims a dotted name whose first segment is a typo of a package or a declared dependency.** `pgk.core.run` and `numpyy.fft`, one edit from the package `pkg` or the dependency `numpy`, are identifier claims whose reason names the near name: `unresolved_identifier` under the default `identifiers = "unresolved"`, `fail` under `identifiers = "fail"`. They gave no claim, while a typo in a later segment failed. A first segment of two characters or fewer, of the standard library or that is a word of the tree still gives none (#2094).
