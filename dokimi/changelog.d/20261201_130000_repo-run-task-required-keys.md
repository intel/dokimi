<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo run` and the full `eval check` refuse a `task.json` that `eval check --schema-only` refuses for a missing or empty `id`, `family`, `base`, `prompt` or `grader`, or an `id` that differs from the directory name** — with a one-line message naming the key and exit 1; a missing `base` or `prompt` ended in a `KeyError` traceback (exit 5), and a missing `id` or a numeric `prompt` started a cell.
