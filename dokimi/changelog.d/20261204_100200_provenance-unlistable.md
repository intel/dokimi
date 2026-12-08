<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`catalog provenance` exits 2 for a directory under `--root` that cannot be listed, instead of a smaller table** — the scan's error row for such a directory has no `SKILL.md`, and the command skipped it without a word, so the skills under it were missing from the table and its summary. It now exits 2 naming the directory and prints no table. A `SKILL.md` that is a link out of `--root` counts as none, since the command does not read it. A manifest entry with no file is still skipped, as `catalog check` reports it (#1480).
