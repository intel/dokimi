<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` reads a fenced code block inside a block quote as code** — a link inside it is no longer checked as a link, and the commands of a quoted `sh` fence are checked. The fence ends with its quote.
- **`skill novelty` and `trace prefilter` read a fenced code block inside a block quote as one code span** — it was read as sentences, so its lines could be offered as claims or knowledge atoms.
