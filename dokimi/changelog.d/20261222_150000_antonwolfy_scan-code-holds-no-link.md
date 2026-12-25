<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan`: indented code and a code span of two or more backticks hold no link and no path claim.** The scan read a link and a path on every line outside a fence and outside a span of one backtick, so `    [x](docs/missing.md)` (indented code, also by a tab, under a list item or in a block quote), ``` Read ``[x](docs/missing.md)``. ``` and ``` `` `docs/missing.md` `` ``` gave a `link` or `path` claim, `fail` when the file is missing. It now takes the code from markdown-it-py, as CommonMark reads it: a code span of any backtick length and indented code hold no claim, and a span of one backtick in prose is still a path claim with the same text. A ` ``` ` line indented four columns after a blank line or right after a paragraph line (where it continues the paragraph), or inside an HTML block, no longer opens a code fence: the scan read the lines after it, up to a closing run or the end of the file, as fenced code (checked as shell commands, with no link or path claim), and now reads them as CommonMark does, so such a file can get new `link` and `path` claims, `fail` ones too. A repository whose guidance holds such a missing link or path now has fewer `fail` claims, so `--fail-on fail` may exit 0 where it exited 1, and a `--baseline` comparison against a report of an earlier version counts the claim that failed there as `fixed` and lists it as `gone` (#2245).
