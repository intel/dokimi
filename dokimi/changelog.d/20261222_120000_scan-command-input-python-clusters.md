<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` reads `-c` and `-m` inside combined `python` short options, and records no match for a wildcard that names a directory.** `python -ucpass -m pkg` and `python -ucpass ci/missing.py` run `-c pass`, so the later words are its arguments and give no claim, and `python -um pkg` is read as `python -m pkg`; a wildcard such as `python tools/*.py` that matches a directory with a `__main__.py` is `ok` without the entry point as its `match`, so renaming that directory no longer fails `--baseline` (#2076).
