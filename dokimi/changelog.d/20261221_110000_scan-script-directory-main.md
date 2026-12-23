<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` runs a Python directory through its `__main__.py`, fails an extensionless directory run by its path, and reads `python -m` in a Copilot file from the root.** `python tools/build.py` with `tools/build.py/__main__.py` is `ok`, matched to that file, and still `fail` without one; `bash` and a path run directly keep the regular-file rule, so `./build/app` that is a directory is `fail`, not `unresolved`. `python -m pkg` in `.github/copilot-instructions.md` or `.github/instructions/*.instructions.md` looks for `pkg` at the root, not under `.github/` (#2076).
