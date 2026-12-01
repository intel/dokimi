<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`catalog routing` exits 1, not 3, when model calls failed and `--max-usd` then stopped the run** — failed model calls are a runtime failure, so they decide the exit code even when the cap also stopped the run. The cap message, the last line on stderr, now ends with `N of M model call(s) failed, so this exits 1`, so it no longer reads as a plain budget stop; the saved partial file (`"reason": "spend_cap"`, `n_failed`) does not change. A capped run with no failed calls still exits 3.
