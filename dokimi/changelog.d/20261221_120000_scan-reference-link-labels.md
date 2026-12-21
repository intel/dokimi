<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan`: a reference link with no definition is a `fail` claim.** A full reference `[text][label]` and a collapsed one `[label][]` in guidance, outside code, are `link` claims against the labels the file defines: `ok` when it defines the label, else `fail` with `no reference definition [label] in <file>`. Labels match case folded, with inner white space collapsed. A definition defines its label when it has a target on its line or the next one, with or without a space after the colon, and its label may span lines. Adjacent references `[a][x][b][y]` are each read; the brackets in an inline link's target, and the brackets on either side of a code span, are not joined into a reference. A shortcut `[label]`, an image reference and a footnote give no claim. An inline link whose missing target is a label of the same file, `[guide](guide)` next to `[guide]: docs/guide.md`, still fails, and its reason now ends `; [guide] is a reference definition of this file: [guide][guide]?`. A repository whose guidance holds a reference link with no definition now gets a `fail` claim, so a scan that passed before can fail, and so can `--fail-on fail` and `--baseline` gates (#1672).
