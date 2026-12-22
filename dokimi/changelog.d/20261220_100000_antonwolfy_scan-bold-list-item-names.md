<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`repo scan` checks a file name in bold at the head of a list item, such as `- **build.sh** - the build script`, as a path.** The name must follow the list marker (`-`, `*`, `+`, `1.`, `1)`), have no space and have the shape of a path that ends in `/` or in a file suffix (`**CI/CD**`, `**I/O**` and `**3.11/3.12**` give no claim) or be a root file name. A code span of the same line with the same text is the one claim, and the first code span of the item still reads the directory of the parent item. It gets a `path` claim with the rules of a code span (the directory a parent list item names, the nearest base first, the bare-name lookup) and a `match`, so deleting the file fails the scan, `--baseline` included; a bold name that is no file and that the tree lacks, such as `**Node.js**`, is `unresolved`. A bold label (`**Linux:**`, `**README**`), bold later in an item or in a sentence, and bold in a code fence or a code span, a code span that opens on an earlier line of the paragraph and closes after the name included, give no claim (#2074). Backtick runs of a paragraph pair as in CommonMark, so a run that no later run of its length closes is text and a pair of longer runs after it still hides a name; a thematic break or a setext underline (outside a list, or indented in one) ends the paragraph, and a marker indented four columns past the content of every open item continues it.
