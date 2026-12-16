<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan`: a file `pyproject.toml` declares as generated is settled from the rule that declares it, like an output of a build file.** The scan reads each `path` of `[[tool.scikit-build.generate]]`, `version_file` and `write_to` of `[tool.setuptools_scm]` and `version-file` of `[tool.hatch.build.hooks.vcs]` of the root `pyproject.toml`, whatever `build-backend` names. A missing path equal to one is `unresolved`, not `fail`, with the rule in the reason (`pyproject.toml:6 (`[[tool.scikit-build.generate]]` path) generates it in the build directory`) and as `generated`, and `generated = "ignore"` makes it `unresolved_ignored`. A path in the tree keeps its verdict, and a table or value of the wrong shape declares nothing (#2105).
