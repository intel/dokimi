<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`eval personas discover` exits 1 when its model call fails** (#1555) — a provider error (an invalid key, a rate limit, a timeout, any exception the call raises) or a reply that is not a persona document (not JSON, no personas, an empty `personas` list, a persona short of fields) now ends in one `Error: persona generation failed (...)` line on stderr and exit 1, with no personas file written, instead of a traceback and exit 5. The line holds the error on one line (its line breaks become spaces), and under `--repo --save-analysis` it says that the analysis file saved before the call is kept.
