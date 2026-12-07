<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan` counts an ignored claim apart** (#1489) — `counts`, `by_file`, `by_kind`, `by_source` and `summary.claims` gain `ignored`: how many of the `unresolved` claims are `unresolved_ignored` (a `.dokimi/scan.toml` `[[ignore]]` entry matched). `unresolved` still counts them, so `ok + unresolved + fail == total` holds. The key is absent when no claim is ignored. The console line reads `unresolved 2 (1 ignored)` and `report summary` shows `claims.ignored 1`, so `unresolved` minus `ignored` is what is still open.
