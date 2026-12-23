<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` fails a command input of the wrong type: a directory among the brace alternatives of a script, a file as the source of `sphinx-build`, a directory as a requirements or environment file.** `python tools/{a,b}.py` is `fail` when any alternative is a directory without a `__main__.py`, not only the last one; `sphinx-build docs/source docs/build` is `fail` when `docs/source` is a file; `pip install -r`, `-c`, `uv pip sync` and `conda env create --file` are `fail` when the file is a directory, while `pip install -e` still takes a package directory (#2076).
