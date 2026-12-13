<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`catalog check` reads a line of repeated npm or pnpm options in linear time** — the `install-unpinned` rules for `npm`, `pnpm`, `npm uninstall`, `pnpm remove` and `pnpm dlx` read the options after each `npm` or `pnpm` to the end of the line before the subcommand failed to match, and searched again at the next one: an 84 KB line of `pnpm --fetch-timeout ` repeated took 13.9 s on one machine, and the time grew with the square of the length. A start that fails now marks the options it read, and a later start that reaches them stops there. The findings are unchanged.
