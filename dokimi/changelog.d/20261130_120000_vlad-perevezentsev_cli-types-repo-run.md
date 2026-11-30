<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **A USD cap on `repo run` and `repo hits judge` that is not a number gets the flag's own
  message.** `repo run --max-usd`, `--max-usd-per-cell` and `repo hits judge --max-usd` given a
  value such as `abc` say `must be a positive number of USD, got 'abc'`, as the other `--max-usd`
  flags do, instead of argparse's `invalid _usd value: 'abc'`. They accept and refuse the same
  values as before, with exit 2 (#229).
