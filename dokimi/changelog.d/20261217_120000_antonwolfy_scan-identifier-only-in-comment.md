<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan` marks an identifier the tracked non-doc files spell only in a comment `ok_comment`, and an `[[ignore]]` entry for it is in use.** The claim names the comment's file and line in its `why` (`` `sibling_pkg` found only in a comment, .github/workflows/ci.yml:3 ``), counts under `ok` with a `comment` sub-count (the console reads `ok 5 (1 only in a comment)`), and an `[[ignore]]` entry that matches it counts a hit and makes it `unresolved_ignored`, so the entry is no longer reported as `unused_ignore` and the claim stays settled when the comment goes. A comment is a line starting with `//` or a `/* */` block in a C-family file, and a line starting with `#` in any other file; a trailing comment after code counts as code, and a `/*` in a string, a character literal, a C++ or Rust raw string (`r#"/*"#`), or in a `.js` or `.ts` file a single-quoted string or a template literal (`'./dist/*.js'`, also inside the `${...}` of another template), or a regex literal such as `/"/`, opens no block. No `fail` count or exit code changes (#1863).
