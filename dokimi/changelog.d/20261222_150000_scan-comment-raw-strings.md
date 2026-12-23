<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` reads a Go raw string and a Java, Kotlin or Swift multi-line string as a string, so a `/*` in one no longer opens a block comment.** A `/*` in a Go backtick string (`` `src/*.go` ``), a Java text block, a Kotlin `"""` string or a Swift `"""` or `#"..."#` string used to open a block that ran to the end of the file, so a name the code spells after it counted as spelled only in a comment (`ok_comment` instead of `ok`, and an `[[ignore]]` entry for it applied). In a `.rs` file a character literal now holds one character or one escape, so a lifetime (`'a`) no longer pairs with the next quote on its line and hides a `"` or `/*` after it (#2159). A Kotlin `"""` string ends at the last three quotes of a run of quotes, and a Swift string opened with `#"` or `#"""` skips a `\#"` escape instead of ending there. A string inside a Kotlin `${...}` template or a Swift `\(...)` interpolation (`"${map["key"]}"`) no longer ends the outer string.
