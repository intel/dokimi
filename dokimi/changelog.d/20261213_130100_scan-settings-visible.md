<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan` names the `scan.toml` setting that is off and would settle an open claim** — while `gitignored`, `generated` or `dependencies` is `"unresolved"`, the text output prints one line after `claims:` (`unresolved and settled by a scan.toml setting that is off: 1 gitignored (gitignored = "ignore"), ...`), `report summary` shows it as an `info` finding `settings-hint` at the manifest, and the `scan_config` block of `repo_readiness.v1` counts the claims in `gitignored_open`, `generated_open` and `dependencies_open`. No status, count, `incomplete` or exit code changes.
