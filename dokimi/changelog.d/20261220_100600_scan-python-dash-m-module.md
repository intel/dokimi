<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan` checks the module of `python -m MODULE`.** In `` `python -m mkl_random` `` or `` `python3 -u -X dev -m pkg.tool` ``, a module whose first part the tree holds as a package or module at an import root (the root or `src/` of the directory of a literal `cd`, else of the tree or of a directory from the file up; a package with an `__init__.py` comes before a module of its name, as in Python) is a `script_path` claim: it resolves to `pkg/tool.py`, or to `pkg/__main__.py` for a package, and is `fail` once that file is gone, with or without an adapter on. It gave no claim, so deleting the module passed. A module the tree does not hold (`pip`, `venv`, `http.server`) and `-m pytest`, which the pytest adapter reads, give none (#2076).
