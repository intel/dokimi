<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`repo scan` calls an `[[ignore]]` entry `redundant` when `generated = "ignore"` or `dependencies = "ignore"` settles its claims, not only `gitignored = "ignore"`** — the entry still applies first, so no status, count, `*_hits` or exit code changes. The `redundant_ignore` finding now names the setting and its rule (`only matches claims that generated = "ignore" settles (meson.build:2 (`custom_target` `gen`)); remove it`), and each `scan_config.ignore[]` entry of `repo_readiness.v1` has a `settled_by` (`{"setting", "rule"}`, or `null` for an entry that is needed or matched nothing) next to `gitignore`, which keeps its meaning. An entry for a name that a `generated` or `dependencies` setting settles used to get no notice.
