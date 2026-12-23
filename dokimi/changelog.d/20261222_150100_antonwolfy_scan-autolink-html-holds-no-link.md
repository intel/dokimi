<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan`: an autolink and raw HTML hold no link and no path claim.** The scan had no notion of an autolink or of HTML, so `See <https://example.invalid/[x](docs/missing.md)>.`, `<a title="[x](docs/missing.md)">`, `<!-- [x](docs/missing.md) -->` and a link or a code span in an HTML block (`<div>` to its blank line) gave a `link` or `path` claim, `fail` when the file is missing. It now takes them from markdown-it-py, as CommonMark reads them: the whole autolink is one URI and raw HTML is HTML; a link or a code span beside them on the same line is still read. A bold file name at the head of a list item on a line of an HTML block, or with a tag in it (`**docs/<name>/x.md**`), is no path claim either. A list item's line inside an HTML block (`- ``` `) no longer opens a code fence, so the lines after the block are read as CommonMark reads them and can get new claims, `fail` ones too. A repository whose guidance holds such a missing link or path now has fewer `fail` claims, so `--fail-on fail` may exit 0 where it exited 1, and a `--baseline` comparison against a report of an earlier version counts the claim that failed there as `fixed` and lists it as `gone`; `repo scan --online` no longer probes a link written inside them (#2246).
