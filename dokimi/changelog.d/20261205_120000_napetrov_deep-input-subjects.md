<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **Subject descriptor and awareness arms file errors name the file** — a TOML subject descriptor nested past the parser's limit or failing when read now exits 2 with `<file> is not valid TOML: ...` or `cannot read <file>: ...`. A TOML descriptor with invalid UTF-8 or syntax also names the file and exits 2. `catalog list --kind subject` reports the same messages as `ERROR` lines and exits 0. An awareness `arms.v1` file that `subjects run` reads back exits 2 and names the file when it exceeds the JSON parser's nesting limit, contains invalid UTF-8, fails to read or has a JSON list at its root.
- **A promptfoo code config whose node output is nested too deeply is refused, not a traceback** — a config (`.js`, `.mjs`, `.cjs`, `.ts`) whose output nests past the parser's limit now exits 2 with `<config>: node wrote a config nested too deeply to read`, instead of a traceback.
