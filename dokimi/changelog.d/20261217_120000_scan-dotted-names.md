<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` reads a `{a,b}` brace in a backticked dotted name as alternatives.** `pkg.interfaces.{numpy_fft, scipy_fft}`, with or without the blank after the comma, is one identifier claim, `ok` when every alternative is and otherwise the first failing alternative's status with that alternative in the reason, as a path brace is; it gave no claim, so renaming one of the modules passed (#2093).
- **`repo scan` reads a dotted name in a nested guidance file relative to its package.** `sub.mod.Thing` in `pkg/AGENTS.md` is read at `pkg/`, the nearest of the file's directory and those above it that is inside a package and holds the first segment, and its reason names the module's file; it gave no claim, so renaming the module passed. Its `fail` stays `fail` under the default `identifiers = "unresolved"`, as one from the root does (#2088).
