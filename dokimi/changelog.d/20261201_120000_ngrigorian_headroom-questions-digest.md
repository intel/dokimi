<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`eval headroom` no longer pools reference scorings of a questions file edited at the same
  path.** `eval score reference` now stamps `questions_sha256` (a digest of each question id with
  its `grading` block, so adding or removing a question changes it too) next to `questions` in
  `reference_scoring` (arms) and `run_metadata` (eval). `eval headroom` exits 2 when two
  reference-scored inputs carry different digests, and the message says the file at that path held
  other grading. An input scored before the stamp keeps the scorer and path check only, and a copy
  of one run scored before and after the stamp counts once (#356).
