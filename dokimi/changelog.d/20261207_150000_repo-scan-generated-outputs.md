<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan`: a missing path a build file declares as an output is settled from the build rule, not only from `.gitignore`.**
  The scan reads the outputs with a literal name from Meson `custom_target(output: ...)` and `configure_file(output: ...)`, CMake `add_custom_command(OUTPUT ...)` and `configure_file(<input> <output>)`, and the `out` and `outs` names of a Bazel `BUILD` file (a target `name` is no output). A missing path that is a bare name equal to one of them is `unresolved` rather than `fail`, with the rule in the reason (`meson.build:146 (`custom_target` `gen_c`) generates it in the build directory`) and as a `generated` field of the claim. A computed name is skipped, and a path under a directory the tree holds keeps its status. `generated = "ignore"` in `.dokimi/scan.toml` makes such a claim `unresolved_ignored`, like `gitignored = "ignore"`; the `scan_config` block lists `generated` and `generated_hits` (#1708).
