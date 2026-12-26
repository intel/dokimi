<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` checks a path with a `?`.** `` `ci/lint?.yml` `` gave no claim, so a stale one passed. A span with a `?` and the shape of a path (a slash or a file extension) is read as a glob now, as one with a `*` is, also in a list item under one that names a directory and with `--baseline`. A word of a command (`pytest tests/test_?.py`) is a glob too, where it was looked up as a file of that name and failed. A lazy quantifier (`.*?/x.py`), a bold question (`**src/setup.py?**`) and a span with a `[` (`lint[1].yml`) stay no claim (#2238).
