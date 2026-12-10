<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A pattern with two `**` segments in a row, the last one trailing, no longer matches an empty path** — `--arm LABEL='**/**'` of the `context` commands (and any other pattern `dokimi.pattern_glob.expand` reads) returned `''` besides the paths `glob.glob` gives, so the empty string reached the path reader. Now `**/**` and `**/**/**` give what `glob.glob(recursive=True)` gives; `**/x` still matches `x` in the working directory.
