<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A `golden_manifest` `include` pattern that lists a directory outside the root through a link in the root, and cannot list it, is an error** — with `link` pointing to an unlistable `outside` directory, `link/*.md` dropped a file link in it that leads back to a document inside the root, so `select_docs` returned a smaller set (counted against `min_docs`) without a word. It now raises `DocSelectionError` naming `link` (`benchmark run` exits 2), and the same for an unlistable directory below it that `link/**/*.md` or `link/*/*.md` lists. A directory outside the root that a `..` in the pattern reaches, and one only named by a literal part, is still not listed, so it is not an error (#1700).
