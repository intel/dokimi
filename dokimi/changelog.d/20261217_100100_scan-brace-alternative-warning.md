<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan` warns for an alternative of a `guidance.globs` brace that matches no file** — a brace still selects what any alternative selects, so `{**/AGENTS.md,**/CLAUDE.md}` in a tree with only an `AGENTS.md` reads it. `warnings` now holds one `guidance glob alternative matches no file: <alternative> (of <glob>, which matches another file)` for each alternative that matches nothing while the glob matches a file. `status`, the counts, `incomplete` and the exit code do not change. A CI step that fails on any warning of a `repo.yaml` with such a brace now sees it (#1745).
