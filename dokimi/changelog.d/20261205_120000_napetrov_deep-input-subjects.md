<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A deeply nested, non-UTF-8 or unreadable subject descriptor or awareness arms file is refused, not a traceback** — a TOML subject descriptor nested past the parser's limit, or one that cannot be read, printed a traceback and exited 5; it now exits 2 with `<file> is not valid TOML: ...` or `cannot read <file>: ...`. A TOML descriptor that is not UTF-8 already exited 2, without naming the file; it now names it, `<file> is not UTF-8 text: ...`. A TOML descriptor with a syntax error also names the file now, `<file> is not valid TOML: ...`, with the same exit code. The same message is the `ERROR` line of `subjects list`, whose exit code is unchanged. An awareness `arms.v1` file that `subjects run` reads back, nested past the parser's limit, not UTF-8 or unreadable, printed a traceback and exited 5; it now exits 2 naming the file (`cannot read <file>: ...` for an unreadable one). An arms file that is not valid JSON at all, such as one an interrupted cell left, keeps its current error.
- **A promptfoo code config whose node output is nested too deeply is refused, not a traceback** — a config (`.js`, `.mjs`, `.cjs`, `.ts`) whose output nests past the parser's limit now exits 2 with `<config>: node wrote a config nested too deeply to read`, instead of a traceback.
