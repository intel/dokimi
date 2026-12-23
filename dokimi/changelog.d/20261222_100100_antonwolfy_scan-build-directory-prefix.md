<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan`: a path written through the build directory, such as `build/gen.h` or `build/tests/toy_tests`, is settled from the build rule that declares the output, so it is `unresolved` with the rule and `generated = "ignore"` settles it.** The build directory right below a directory the path is tried from (the guidance file's directory or an ancestor) is taken off before the path is compared with a declared output's path, and what is left stays below that directory (`build/gen.h` in `sub/AGENTS.md` is the output `sub/gen.h`): the first segment when a tracked `.gitignore` ignores it (a rule that matches a directory deeper down, as `gen/` does `build/gen`, does not count), else a first segment `build`, `_build`, `builddir` or `out` that the tree does not hold. A path that is only that directory, a leading directory that is neither ignored nor one of those names (`dist/gen.h`) and a build directory name the tree holds (a tracked `build/` or a link to a directory is a source directory) keep their verdict, and a claim with the prefix is never turned `fail` (#2121).
