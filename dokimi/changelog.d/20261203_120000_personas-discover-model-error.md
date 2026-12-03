<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`eval personas discover` exits 1 when its model call fails** (#1555) — a provider error (an invalid key, a rate limit, a timeout, any exception the call raises) or a reply that is not a persona document now ends in one `Error: persona generation failed (...)` line on stderr and exit 1, with nothing written, instead of a traceback and exit 5.
