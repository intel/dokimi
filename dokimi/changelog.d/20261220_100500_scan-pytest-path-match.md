<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan --baseline` fails a `pytest_path` claim whose meant file is gone.** A `pytest` command in a nested guidance file that named a test file by a relative path resolved to the nested copy; after that copy was deleted the claim resolved to the same path at the root and `--fail-on fail` still exited 0. The claim now records the file it resolved to (`match`, as `path` and `script_path` claims do), so the deletion is `fail_regressed` and the scan exits 1. The `pytest_module` claim of `pytest --pyargs` and the `cmake_src` claim of `cmake -S` record theirs too, and a baseline written before `match` existed is read the same way for its `ok` `pytest_path` claims (#1950).
