<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- `catalog eval --json` has a `data.evaluation_rows` field: the individual skill paths and their evaluation states.

### Fixed

- Catalog checks accept standard text and emoji presentation for the information symbol and four punctuation marks. Stray variation selectors still produce a warning.

- Catalog checks distinguish JavaScript variable names from retired model IDs (a use counts only where the declaration is visible: its block, its loop, or a `var`'s function; a TypeScript type argument and JSX text stay mentions), Markdown block definitions from ordinary text, and install operands from directory placeholders and keyword arguments.
- Static catalog evaluation counts every skill path when several plugins have a skill with the same name.
- Recognize explicit slash-command activation and a fixed inline Python program that reads piped data with isolated imports.
