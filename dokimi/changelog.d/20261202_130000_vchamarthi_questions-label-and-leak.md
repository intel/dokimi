<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`eval questions generate --product-description`** names what the docs cover in the generation
  prompts in place of `--product`, which stays the set's recorded product. With `--doc-source local:`,
  generate warns when the product label is in more than a quarter of the questions and the docs never
  name it: the generator took a label for a package. The docs are the files the generator reads, and nothing is
  claimed when they were not read in full. A rerun with another `--product-description` extracts its topics again. It also notes that the set has no grading block,
  so `eval leak` needs `eval import` first.
- **`eval headroom --min-gap`** (default 0.05): an item no arm beats the no-skill arm on by this much is
  marked `no_gap`, so a judge-graded set whose baseline never reaches the ceiling still shows where the
  skill made no difference.

### Changed

- **`eval headroom` now reports `no_gap` by default** (`--min-gap` 0.05): existing calls print `no_gap` rows and a note,
  show the count as a part of `unflagged`, and write the new `no_gap` keys. `--min-gap 0` gives the old output. An
  arm that scores below the baseline is `no_gap` too: the rule measures a missing improvement, not a difference.

- **`eval leak`** on items with no grading block says how many have none and names `eval import` as the
  missing step, instead of only listing each item as unchecked.
