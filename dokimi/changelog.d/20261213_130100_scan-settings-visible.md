<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan` names the `scan.toml` setting that is off and would settle an open claim** — while `gitignored`, `generated` or `dependencies` is `"unresolved"`, the text output prints one line after `claims:` (`unresolved and settled by a scan.toml setting that is off: 1 gitignored (gitignored = "ignore"), ...`), `report summary` shows it as an `info` finding `settings-hint` at the manifest, and the `scan_config` block of `repo_readiness.v1` counts the claims in `gitignored_open`, `generated_open` and `dependencies_open`. No status, count, `incomplete` or exit code changes.
- **`repo scan` and `report summary` name the `scan.toml` the scan applied** — the text output prints `settings: .github/dokimi/scan.toml (identifiers fail, 2 [[ignore]] entries)` after the `claims:` line, and `report summary` shows it as an `info` finding `settings` at the settings file, so a `scan.toml` moved to a path the scan does not read shows as `settings: none (defaults)` instead of a passing run that looks the same. A file with an error reads `(not applied: 1 error)`. Both lines are also `summary` facts of the scan (`settings`, `settings_off`), so the check row names them when the findings table is cut off at 100 rows. Reports with no `scan_config` get no line, and no status, count, `incomplete` or exit code changes.
