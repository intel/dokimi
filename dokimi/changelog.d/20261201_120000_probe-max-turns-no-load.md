<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`catalog trigger-probe` says which runs that hit `--max-turns` were scored as no load** — `max_turns_hit` still counts every run that ended on `--max-turns`, including those that had already called a `Skill` and are scored as a load. The output and the stdout JSON now also carry `max_turns_no_load`, the runs that hit the cap with no `Skill` call, and the docs and the `--max-turns` help name both. A stored output differs from a new one only by the added key.
