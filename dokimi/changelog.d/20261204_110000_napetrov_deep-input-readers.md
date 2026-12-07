<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A deeply nested native log or JSON subject descriptor is refused, not a traceback** — a JSON file nested past the parser's recursion limit printed a `RecursionError` traceback from `eval native-import` (the Inspect and promptfoo log) and from `catalog show --kind subject` (a `.json` subject descriptor). It now exits 2 with `<file> is not valid JSON: ...`, as a malformed file does. A log or JSON descriptor that cannot be read at all (missing, a device, not UTF-8) is an input error naming the file too, not an OS or decode traceback. A dataset cell whose JSON string (SWE-bench `FAIL_TO_PASS` / `PASS_TO_PASS`) is nested too deeply is read as not a list, and a `json_match` ideal nested too deeply is dropped with the same note as one that is not JSON.
