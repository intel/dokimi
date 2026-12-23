<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` reads more forms of a command's files and modules.** A literal test node after a path with no brace is checked in each file the path matches, as after a brace: a wildcard or placeholder path (`pytest tests/<file>.py::test_removed`), and a path found by its bare name or below another directory (`pytest test_a.py::test_removed`). A bare source directory of `sphinx-build` that no file has (`docsz`) is `fail`, not `unresolved`, unless a `.gitignore` rule, a build rule or a declared dependency explains it. `bash -euo pipefail ci/build.sh` skips the value of the combined flag, so the script is a claim. After `python -c` (also `-cCODE`) or `-` for stdin, a later `-m pkg` or `script.py` is an argument and gives no claim. A directory named `__main__.py` or `mod.py` is not the file `python -m` runs (#2076).
