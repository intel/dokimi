<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` reads `python -m` into a top-level namespace package, keeps a module named `__main__` across a form change, and reads the prompted command after pasted output that ends in a backslash.** `python -m tools.gen` with `tools/` holding no `__init__.py` gave no claim, so deleting `tools/gen.py` passed `--baseline --fail-on fail`; a regular package or module of the name at any import root still comes first. A `--pyargs pkg.__main__` or `python -m pkg.__main__` module that became a package no longer reads as a new failure. In a console fence, an unprompted `output \` line after a prompt is output, so it no longer joins the next `$ bash ci/check.sh`, which gets its script claim (#2076).
