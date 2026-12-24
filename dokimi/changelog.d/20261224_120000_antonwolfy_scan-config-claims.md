<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan` checks a TOML table the guidance names.** A code span such as `[tool.toy-ci]` on a line that names a TOML file of the tree (`pyproject.toml`) is a `toml_table` claim: `ok` with the line of its header, `fail` when the file has no such table, so renaming or removing it now fails `--fail-on fail`. On a line that names no TOML file, a `[project]`, `[build-system]` or `[tool...]` table is read in the nearest `pyproject.toml`, and a missing one is `unresolved`, which `--baseline` turns into `fail_regressed` when it resolved there. An array value (`["linux"]`), a pip extra (`[test]`) and any other bracketed span give no claim. A scan of an unchanged repository can find more claims than before, and a stale table name can turn a gate red: fix the guidance, or add an `[[ignore]]` entry with `kind = "toml_table"` (#2089).
