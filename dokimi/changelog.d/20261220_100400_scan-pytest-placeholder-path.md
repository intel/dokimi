<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` reads a `<placeholder>` in a `pytest` path as a glob.** `pytest tests/<file>.py::<test>` dropped the whole path, so renaming `tests/` passed `--fail-on fail`. The path is now a `pytest_path` claim with each placeholder as `*` (`tests/*.py`), `ok` when a file matches and `unresolved` when none does (also when `tests/` still holds other files), which `--baseline` fails as `fail_regressed`; the `<test>` node is not checked, and a literal path before a placeholder node (`tests/missing.py::<test>`) is an ordinary claim that `fail`s when the file is missing. A real expansion (`$TESTS`, `${DIR}`), a literal `$_` and a path of placeholders alone still give no claim (#2076).
