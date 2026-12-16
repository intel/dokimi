<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan`: a file `pyproject.toml` declares as generated is settled from the rule that declares it, like an output of a build file.** The scan reads each `path` of `[[tool.scikit-build.generate]]`, `version_file` and `write_to` of `[tool.setuptools_scm]` and `version-file` of `[tool.hatch.build.hooks.vcs]` of the root `pyproject.toml`, whatever `build-backend` names. A missing path equal to one is `unresolved`, not `fail`, with the rule in the reason (`pyproject.toml:6 (`[[tool.scikit-build.generate]]` path) generates it in the build directory`) and as `generated`, and `generated = "ignore"` makes it `unresolved_ignored`. A path in the tree keeps its verdict, and a table or value of the wrong shape declares nothing (#2105).
- **`repo scan`: an executable that CMake `add_executable` or Meson `executable` builds is settled from its target, so `./toy_tests` is `unresolved` with the rule and `generated = "ignore"` makes it `unresolved_ignored`.** The name of `add_executable(<name> ...)` (not an `IMPORTED` or `ALIAS` target, no `${...}` name) and the literal first string of `executable('<name>', ...)` are declared as `<name>` and `<name>.exe` in the build directory of their file. A library is not read: its file name depends on the platform (#2113).
- **`repo scan`: the output of a Meson `generator()` is read for each literal `.process()` argument.** For `gen = generator(prog, output: '@BASENAME@', ...)` and `gen.process('src/loops.c.src')` the scan declares `loops.c` (`@BASENAME@` is the input's file name without its last suffix, `@PLAINNAME@` its file name) with the rule `meson.build:1 (`generator` `gen`)`, so a claim that names it is `unresolved` with the rule and `generated = "ignore"` settles it. A `.process()` argument that is a variable, a call or a list built elsewhere stays skipped (#1734).
