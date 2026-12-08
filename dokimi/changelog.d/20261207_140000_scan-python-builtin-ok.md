<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` reads a name of the running Python's `builtins` (`ImportError`, `TypeError`, `DeprecationWarning`) as `ok_builtin`** — it was `unresolved_identifier`, and `fail` with `identifiers = "fail"`, unless the code spelt it, so every repository wrote one `[[ignore]]` entry per builtin; the verdict holds with either setting, an `[[ignore]]` entry for a builtin now matches nothing, and a misspelt name keeps its verdict.
