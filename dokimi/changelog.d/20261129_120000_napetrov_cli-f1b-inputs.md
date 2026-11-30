<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **The questions file of `evaluate` is `--questions` (part of #94, F1b).** `evaluate --custom-questions` is now
  `evaluate --questions FILE`, the spelling every other command uses for a questions JSON file. The old spelling
  exits 2 and prints the new command. The file is read the same way, and the errors name `--questions`.
