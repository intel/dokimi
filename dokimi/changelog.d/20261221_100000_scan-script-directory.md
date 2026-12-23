<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` fails a script that is a directory.** A script the tree holds only as a directory (`python tools/gen.py` with `tools/gen.py/` a directory, or the script of `bash`, `sh` or a command run by its path) is a `script_path` `fail`, not `ok`: a directory is not a file the command runs (#2076).
