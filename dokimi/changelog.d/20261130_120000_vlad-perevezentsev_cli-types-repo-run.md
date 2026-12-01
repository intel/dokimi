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

- **A refused count prints the parsed integer and quotes the value like the other integer
  flags.** The positive count flags (`--reps`, `--concurrency`, `--top-k` and the others that take
  a count of at least 1) say `must be >= 1, got -1` for `-01`, where they echoed `-01`, and show
  a value that is not an integer as Python quotes it: `a'b` reads `got "a'b"` and a backslash is
  doubled. They accept and refuse the same values as before, with exit 2 (#229).
