<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`catalog check`: `legacy-model-id` reads a retired model ID spelled with a typographic hyphen, wrapped
  after a hyphen, or split by backticks.** An ID such as `claude-3-opus-20240229` written with U+2010 to U+2014,
  U+2212, U+FE63 or U+FF0D, broken after a hyphen at the end of a line (quote markers and indentation of the next
  line ignored, a blank line never joined), or written as ``` `claude-3-opus-``20240229` ``` is now reported on the
  line where it starts. The dash fold is shared with `pipe-to-shell`, `permission-bypass-flag` and
  `install-unpinned`, so a look-alike dash in a flag now reads as `-` there too (#1298). A wrapped or split
  ID is reported only where the letters-folded text ends it too (`gpt-` then `4.１` is `gpt-4.1`, not `gpt-4`), and
  `install-unpinned` keeps `foo-bar` and `foo–bar` as two packages.
