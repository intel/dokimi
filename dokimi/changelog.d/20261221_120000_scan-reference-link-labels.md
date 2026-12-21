<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan`: a reference link with no definition is a `fail` claim.** A full reference `[text][label]` and a collapsed one `[label][]` in guidance, outside code, are `link` claims against the labels the file defines: `ok` when it defines the label, else `fail` with `no reference definition [label] in <file>`. Labels match case folded, with inner white space collapsed. Definitions and uses are read as CommonMark reads them, by markdown-it-py: a definition defines its label when it has a valid destination on its line or the next one (`[guide]:` followed by `# Heading` defines nothing), with or without a space after the colon, and its label may span lines; the text of a use may hold balanced brackets (`[see [details]][missing]`) and a use may span lines. Adjacent references `[a][x][b][y]` are each read. A code span of any backtick length, indented code, an autolink (`<https://host/[a][b]>`), raw HTML, and the destination or title of a definition or an inline link hold no use. A shortcut `[label]`, an image reference and a footnote give no claim. An inline link whose missing target is a label of the same file, `[guide](guide)` next to `[guide]: docs/guide.md`, still fails, and its reason now ends `; [guide] is a reference definition of this file: [guide][guide]?`. A repository whose guidance holds a reference link with no definition now gets a `fail` claim, so a scan that passed before can fail, and so can `--fail-on fail` and `--baseline` gates (#1672).
