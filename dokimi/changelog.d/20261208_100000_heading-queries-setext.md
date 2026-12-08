<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`skill routing --queries-from-headings` takes a level 2 heading written with a `---` underline and a `##` or `###` heading indented up to three spaces** — it no longer takes a `##` line inside an HTML comment, and still takes none inside a fenced code block that opens on a list marker's own line (a marker followed by five or more columns of space opens indented code there, not a fence, so a heading after it is taken).
