<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A pattern that ends in `**` after a file or a broken link matches nothing, as `glob.glob` gives** — `--arm LABEL=run.jsonl/**` of the `context` commands (and any other pattern `dokimi.pattern_glob.expand` reads) matched `run.jsonl/`, the file with a trailing slash. Now the empty match of a trailing `**` is kept only for a directory (a link to one included). `pkg/**` still gives `pkg/` and what is under it.
