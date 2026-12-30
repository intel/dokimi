<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`eval check --schema-only` and `repo reach` warn for a brace alternative of a guidance glob that matches no file.** Only `repo scan` said that `{**/AGENTS.md,**/CLAUDE.md}` finds no `CLAUDE.md`. `eval check --schema-only` now gives the same warning, and with task bases only for an alternative that matches at neither the eval tree nor any base, so its `--fail-on warn` can fail on one. `repo reach` prints the guidance glob warnings on stderr, the one for a glob that matches nothing included, which it dropped before; its output and exit code do not change (#2130).
- **`repo scan` and `eval check --schema-only` warn for a brace alternative of `guidance.also_scan` that matches no file.** `{CONTRIBUTING,HACKING}.md` with no `HACKING.md` was silent. The warning is no reason for `incomplete` and changes no `repo scan` exit code; an entry that matches nothing at all still makes the scan incomplete (#2130).
