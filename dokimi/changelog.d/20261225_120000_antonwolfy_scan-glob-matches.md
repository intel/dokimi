<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` names the nearest match of a path or glob found below a directory the text does not name.** An `ok_suffix` claim (`src/k.hpp` or `src/k*.hpp` in `b/AGENTS.md`, with `a/x/src/k.hpp` and `b/y/src/k.hpp` in the tree) named the first match in path order, `a/x/src/k.hpp`; its reason, and the `match` of a path, now name `b/y/src/k.hpp`, by the order a bare name has: under a directory the same list item names, then the one sharing the most directories with the guidance file, a match inside a submodule last. `--baseline` so follows the file the line is about (#2218).
- **`repo scan` reads a glob in the guidance file's directory as that directory is written.** A `?` or `*` in the directory's own name was part of the pattern, so `sub/gen_*.cfg` in `src/pkg?/AGENTS.md` was `ok` through `src/pkga/sub/gen_a.cfg`, a file of another directory. The directory is a literal prefix now, for the match, for the `.gitignore` rules asked about a glob that matches nothing, and for the files a pytest node (`tests/test_*.py::test_x`) is read in; such a glob is `fail` when its directory exists and nothing in it matches (#2239).
