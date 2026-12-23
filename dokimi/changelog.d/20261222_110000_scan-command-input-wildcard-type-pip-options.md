<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` checks the type of the first path a wildcard operand of a script, an install file or a `sphinx-build` source matches, and reads `pip install` after interpreter options.** `python tools/*.py` is `fail` when the first match is a directory without a `__main__.py`, and `sphinx-build docs/* out` when it is a file, as the literal operands are; `python -u -m pip install -r env/a.txt`, `python -X dev -m pip install ...` and `python -mpip install ...` give the same claim for `env/a.txt` as `pip install -r env/a.txt` (#2076).
