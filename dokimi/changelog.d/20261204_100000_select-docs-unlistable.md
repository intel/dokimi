<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A `golden_manifest` `include` pattern that has to list a directory it cannot list is an error, not a smaller document set** — `select_docs` skipped such a directory (mode `0o111`, non-root), so `docs/**/*.md` with an unlistable `docs/sub` selected `docs/top.md` alone and counted that against `min_docs` and `max_docs`. It now raises `DocSelectionError` naming the directory (`benchmark run` exits 2), also when an `exclude` entry such as `docs/sub/**` drops the directory, because a link inside it could lead to a document the `exclude` list keeps. Fix its permissions to run. A directory outside the root, or one only named by a literal part (`docs/sub/a.md`), is not listed, so it is not an error (#1383).
