<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` does not fail a release on a changelog fragment the guidance names by its path from the root.** Once a release deleted `changelog.d/123.fixed.md`, the claim was `fail` (`changelog.d/ exists but changelog.d/123.fixed.md does not`), with or without `--baseline`. A missing file directly in the fragment directory the root `pyproject.toml` or `towncrier.toml` declares is now `unresolved`, with the note `a changelog fragment of changelog.d/ (pyproject.toml [tool.towncrier] directory), which a release deletes`; so are a glob (`changelog.d/*.fixed.md`), a brace, and a bare name in a list item under one that names the directory. A claim the baseline report already holds as `fail_regressed` in its place stays so. A README, the configured template, a directory, a file of another directory and a Markdown link to a missing fragment still fail. A typo in a fragment's path is `unresolved` too, so it no longer fails (#2225).
