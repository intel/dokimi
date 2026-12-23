<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` reads a Kotlin or Swift block comment as nesting, as it does a Rust one.** `/* a /* b */ only_here */ x` in a `.kt` or `.swift` file used to end at the first `*/`, so `only_here */ x` was read as code and a name only that comment spells counted as `ok` instead of `ok_comment`. The comment now ends at the `*/` that balances its first `/*`, and an unclosed nested one runs to the end of the file (#2198).
