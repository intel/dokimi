<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A `golden_manifest` `include` pattern that has to list a directory it cannot list is an error, not a smaller document set** — `select_docs` skipped such a directory (mode `0o111`, non-root), so `docs/**/*.md` with an unlistable `docs/sub` selected `docs/top.md` alone and counted that against `min_docs` and `max_docs`. It now raises `DocSelectionError` naming the directory (`benchmark run` exits 2). The walk follows `Path.glob`: a directory a wildcard part reaches through a link is listed too, while a directory the pattern never lists (outside the root, under an `exclude` entry that drops everything below it such as `docs/sub/**`, or one whose pattern matches every document the include can still select below it such as `docs/*.md` for `docs/**/*.md`, not one for a single file name such as `docs/*/x`, or only named by a literal part such as the `sub` of `docs/sub/a.md` or the `a.md` of `docs/*/a.md`) is still not an error, except that a directory with a link to a directory below it, or an include with a `..` part left to walk, is not left out for an `exclude` entry, since the entry is judged on the name the walk reaches the path by and the selection on where the link or the `..` leads (#1383).
