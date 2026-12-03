<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`gitignored = "ignore"` in `.dokimi/scan.toml` counts every claim a tracked `.gitignore` ignores as ignored** — one line settles all gitignored build outputs the guidance names, where an `[[ignore]]` entry per name was needed; the default `"unresolved"` is unchanged, and a `fail` claim or a missing path no rule matches is left alone.
