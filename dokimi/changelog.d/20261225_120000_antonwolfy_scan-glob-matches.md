<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` names the nearest match of a path or glob found below a directory the text does not name.** An `ok_suffix` claim (`src/k.hpp` or `src/k*.hpp` in `b/AGENTS.md`, with `a/x/src/k.hpp` and `b/y/src/k.hpp` in the tree) named the first match in path order, `a/x/src/k.hpp`; its reason, and the `match` of a path, now name `b/y/src/k.hpp`, by the order a bare name has: under a directory the same list item names, then the one sharing the most directories with the guidance file, a match inside a submodule last. `--baseline` so follows the file the line is about (#2218).
